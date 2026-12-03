"""Basic WebSocket frame stream decoder and case evaluator."""
import base64

from .wire import WebSocketProtocolError, decode_single_frame, validate_close_payload


class SchemaError(ValueError):
    """Error raised for malformed case input."""


class WebSocketFrameDecoder:
    def __init__(self, extensions=(), max_frame_payload=65536, max_message_size=1048576):
        self.extensions = tuple(extensions)
        self.max_frame_payload = max_frame_payload
        self.max_message_size = max_message_size
        self._buf = bytearray()
        self._frag_op = None
        self._frag_buf = bytearray()
        self.frames = []
        self.events = []

    def feed(self, chunk):
        if chunk:
            self._buf.extend(chunk)
        while True:
            res = decode_single_frame(self._buf, self.extensions, self.max_frame_payload)
            if res is None:
                return
            frame, payload, used = res
            del self._buf[:used]
            self.frames.append(frame)
            op, fin = frame["opcode"], frame["fin"]
            if op == 0x9:
                self._frag_op = None
                self.events.append({"type": "ping", "payload_hex": payload.hex(), "size": len(payload)})
            elif op == 0xA:
                self._frag_op = None
                self.events.append({"type": "pong", "payload_hex": payload.hex(), "size": len(payload)})
            elif op == 0x8:
                code, reason = validate_close_payload(payload)
                self.events.append({"type": "close", "code": code, "reason": reason, "size": len(payload)})
            elif op in (0x1, 0x2):
                if fin:
                    txt = payload.decode("utf-8", errors="replace") if op == 0x1 else None
                    self.events.append({"type": "message", "opcode": op, "compressed": False, "text": txt, "payload_hex": payload.hex(), "size": len(payload)})
                else:
                    self._frag_op, self._frag_buf = op, bytearray(payload)
            elif op == 0x0:
                self._frag_buf.extend(payload)
                if fin and self._frag_op is not None:
                    raw = bytes(self._frag_buf)
                    txt = raw.decode("utf-8", errors="replace") if self._frag_op == 0x1 else None
                    self.events.append({"type": "message", "opcode": self._frag_op, "compressed": False, "text": txt, "payload_hex": raw.hex(), "size": len(raw)})
                    self._frag_op, self._frag_buf = None, bytearray()

    def finish(self, require_eof_complete=True):
        return {"frames": list(self.frames), "events": list(self.events)}


def decode_stream(raw_bytes, extensions=(), max_frame_payload=65536, max_message_size=1048576, require_eof_complete=True):
    dec = WebSocketFrameDecoder(extensions, max_frame_payload, max_message_size)
    dec.feed(raw_bytes)
    return dec.finish(require_eof_complete)


def decode_chunks(chunks, extensions=(), max_frame_payload=65536, max_message_size=1048576, require_eof_complete=True):
    return decode_stream(b"".join(chunks), extensions, max_frame_payload, max_message_size, require_eof_complete)


def evaluate_operation(item):
    op = item.get("op")
    if op == "decode":
        raw = bytes.fromhex("".join(item["raw_hex"].split())) if "raw_hex" in item else base64.b64decode(item["raw_b64"])
        chunks = [raw]
    elif op == "decode_chunks":
        chunks = [bytes.fromhex("".join(c.split())) for c in item["chunks_hex"]] if "chunks_hex" in item else [base64.b64decode(c) for c in item["chunks_b64"]]
    else:
        raise SchemaError(f"unknown op: {op!r}")
    dec = WebSocketFrameDecoder(item.get("extensions", []), item.get("max_frame_payload", 65536), item.get("max_message_size", 1048576))
    try:
        for ch in chunks:
            dec.feed(ch)
        out = dec.finish(item.get("require_eof_complete", True))
        return {"op": op, "ok": True, "close_code": None, "error_code": None, "error": None, **out}
    except WebSocketProtocolError as exc:
        return {"op": op, "ok": False, "close_code": exc.close_code, "error_code": exc.code, "error": str(exc), "frames": list(dec.frames), "events": list(dec.events)}


def evaluate_case(case, default_name="case"):
    name = case.get("name", default_name) if isinstance(case, dict) else default_name
    try:
        return {"name": name, "valid": True, "error": None, "results": [evaluate_operation(o) for o in case["operations"]]}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
