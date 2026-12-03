"""RFC 6455 streaming frame decoder, fragmentation state machine and case runner."""
import base64

from .wire import (
    CONTROL_OPCODES,
    DATA_OPCODES,
    PERMESSAGE_DEFLATE,
    WebSocketProtocolError,
    decode_single_frame,
    validate_close_payload,
)


class SchemaError(ValueError):
    """Error raised for malformed case input rather than protocol violations."""


def _protocol_error(close_code, code, message):
    return WebSocketProtocolError(close_code, code, message)


class IncrementalUTF8Validator:
    """Stateful strict UTF-8 validator (RFC 3629 / RFC 6455 §5.6).

    A multi-byte character may be split across WebSocket fragments: complete
    characters are validated as soon as all their bytes arrive, while the
    unfinished tail is retained and carried into the next fragment.
    """

    def __init__(self):
        self._pending = bytearray()
        self._need = 0

    def feed(self, data):
        pending = self._pending
        need = self._need
        i = 0
        n = len(data)
        while i < n:
            if need:
                # Finish a multi-byte sequence started in an earlier fragment.
                take = min(need, n - i)
                for off in range(take):
                    if (data[i + off] & 0xC0) != 0x80:
                        raise _protocol_error(
                            1007, "INVALID_UTF8",
                            "expected a UTF-8 continuation byte (0x80-0xBF)",
                        )
                pending.extend(data[i:i + take])
                i += take
                need -= take
                if need:
                    self._pending, self._need = pending, need
                    return
                self._check_sequence(pending)
                pending = bytearray()
                continue

            b = data[i]
            if b < 0x80:
                i += 1
                continue
            if b < 0xC2:
                # 0x80-0xBF stray continuation, 0xC0/0xC1 overlong 2-byte lead.
                raise _protocol_error(
                    1007, "INVALID_UTF8",
                    f"invalid UTF-8 lead byte 0x{b:02X}",
                )
            if b < 0xE0:
                need = 1
            elif b < 0xF0:
                need = 2
            elif b < 0xF5:
                need = 3
            else:
                # 0xF5-0xFF would encode a code point above U+10FFFF.
                raise _protocol_error(
                    1007, "INVALID_UTF8",
                    f"UTF-8 lead byte 0x{b:02X} encodes a code point above U+10FFFF",
                )
            pending = bytearray((b,))
            i += 1
        self._pending, self._need = pending, need

    @staticmethod
    def _check_sequence(seq):
        length = len(seq)
        if length == 2:
            cp = ((seq[0] & 0x1F) << 6) | (seq[1] & 0x3F)
            if cp < 0x80:
                raise _protocol_error(
                    1007, "INVALID_UTF8", "overlong UTF-8 encoding"
                )
        elif length == 3:
            cp = ((seq[0] & 0x0F) << 12) | ((seq[1] & 0x3F) << 6) | (seq[2] & 0x3F)
            if cp < 0x800:
                raise _protocol_error(
                    1007, "INVALID_UTF8", "overlong UTF-8 encoding"
                )
            if 0xD800 <= cp <= 0xDFFF:
                raise _protocol_error(
                    1007, "INVALID_UTF8",
                    f"UTF-16 surrogate U+{cp:04X} is not valid UTF-8",
                )
        else:  # length == 4
            cp = (((seq[0] & 0x07) << 18) | ((seq[1] & 0x3F) << 12)
                  | ((seq[2] & 0x3F) << 6) | (seq[3] & 0x3F))
            if cp < 0x10000 or cp > 0x10FFFF:
                raise _protocol_error(
                    1007, "INVALID_UTF8",
                    "overlong UTF-8 encoding or code point above U+10FFFF",
                )

    def finish(self):
        """Reject a dangling multi-byte sequence at message end."""
        if self._need:
            raise _protocol_error(
                1007, "INVALID_UTF8",
                "text message ends in the middle of a multi-byte UTF-8 sequence",
            )
        self._pending = bytearray()
        self._need = 0


class WebSocketFrameDecoder:
    """Stream decoder enforcing the full RFC 6455 server-side frame contract."""

    def __init__(self, extensions=(), max_frame_payload=65536, max_message_size=1048576):
        self.extensions = tuple(extensions)
        self.max_frame_payload = max_frame_payload
        self.max_message_size = max_message_size
        self._buf = bytearray()
        self._frag_op = None
        self._frag_compressed = False
        self._frag_buf = bytearray()
        self._utf8 = IncrementalUTF8Validator()
        self.frames = []
        self.events = []

    # -- internal helpers -----------------------------------------------------

    def _reset_fragment(self):
        self._frag_op = None
        self._frag_compressed = False
        self._frag_buf = bytearray()
        self._utf8 = IncrementalUTF8Validator()

    def _append_fragment(self, payload):
        new_size = len(self._frag_buf) + len(payload)
        if new_size > self.max_message_size:
            raise _protocol_error(
                1009, "MESSAGE_TOO_BIG",
                f"reassembled message of {new_size} bytes exceeds limit "
                f"{self.max_message_size}",
            )
        self._frag_buf.extend(payload)
        # Only uncompressed text messages are required to be valid UTF-8.
        if self._frag_op == 0x1 and not self._frag_compressed:
            self._utf8.feed(payload)

    def _emit_message(self):
        op = self._frag_op
        if op == 0x1 and not self._frag_compressed:
            self._utf8.finish()
            text = bytes(self._frag_buf).decode("utf-8")
        else:
            text = None
        raw = bytes(self._frag_buf)
        self.events.append({
            "type": "message",
            "opcode": op,
            "compressed": self._frag_compressed,
            "text": text,
            "payload_hex": raw.hex(),
            "size": len(raw),
        })
        self._reset_fragment()

    def _handle_control(self, frame, payload):
        op = frame["opcode"]
        if op == 0x9:
            self.events.append({
                "type": "ping", "payload_hex": payload.hex(), "size": len(payload),
            })
        elif op == 0xA:
            self.events.append({
                "type": "pong", "payload_hex": payload.hex(), "size": len(payload),
            })
        else:  # 0x8 close
            code, reason = validate_close_payload(payload)
            self.events.append({
                "type": "close", "code": code, "reason": reason, "size": len(payload),
            })

    # -- public API -----------------------------------------------------------

    def feed(self, chunk):
        if chunk:
            self._buf.extend(chunk)
        while True:
            res = decode_single_frame(self._buf, self.extensions, self.max_frame_payload)
            if res is None:
                return
            frame, payload, used = res
            op = frame["opcode"]
            fin = frame["fin"]

            if op in CONTROL_OPCODES:
                # Control frames may be interleaved in a fragmented data message;
                # they never touch the active fragmentation state (RFC 6455 §5.5).
                self._handle_control(frame, payload)
            elif op == 0x0:
                if self._frag_op is None:
                    raise _protocol_error(
                        1002, "UNEXPECTED_CONTINUATION",
                        "continuation frame received without an active fragmented message",
                    )
                self._append_fragment(payload)
                if fin:
                    self._emit_message()
            else:  # data first frame: text (0x1) or binary (0x2)
                if self._frag_op is not None:
                    raise _protocol_error(
                        1002, "INTERLEAVED_DATA_FRAME",
                        "new data frame started before the previous fragmented "
                        "message was finished",
                    )
                compressed = frame["rsv1"]
                if fin:
                    self._frag_op = op
                    self._frag_compressed = compressed
                    self._append_fragment(payload)
                    self._emit_message()
                else:
                    self._frag_op = op
                    self._frag_compressed = compressed
                    self._append_fragment(payload)

            # Commit the frame only after every check and side effect succeeds,
            # so an error report never contains the offending frame itself.
            del self._buf[:used]
            self.frames.append(frame)

    def finish(self, require_eof_complete=True):
        if require_eof_complete:
            if self._buf:
                raise _protocol_error(
                    1002, "TRUNCATED_FRAME",
                    f"stream ended with {len(self._buf)} trailing byte(s) of an "
                    "incomplete frame",
                )
            if self._frag_op is not None:
                raise _protocol_error(
                    1002, "INCOMPLETE_MESSAGE",
                    "stream ended before the fragmented data message received a "
                    "FIN=1 continuation frame",
                )
        return {"frames": list(self.frames), "events": list(self.events)}


def decode_stream(raw_bytes, extensions=(), max_frame_payload=65536,
                  max_message_size=1048576, require_eof_complete=True):
    dec = WebSocketFrameDecoder(extensions, max_frame_payload, max_message_size)
    dec.feed(raw_bytes)
    dec.finish(require_eof_complete)
    return {"frames": list(dec.frames), "events": list(dec.events)}


def decode_chunks(chunks, extensions=(), max_frame_payload=65536,
                  max_message_size=1048576, require_eof_complete=True):
    dec = WebSocketFrameDecoder(extensions, max_frame_payload, max_message_size)
    for chunk in chunks:
        dec.feed(chunk)
    dec.finish(require_eof_complete)
    return {"frames": list(dec.frames), "events": list(dec.events)}


# --------------------------------------------------------------------------- #
# Schema validation and JSON case evaluation
# --------------------------------------------------------------------------- #

def _require_dict(item):
    if not isinstance(item, dict):
        raise SchemaError("each operation must be a JSON object")


def _parse_hex(value, field):
    if not isinstance(value, str):
        raise SchemaError(f"{field} must be a hex string")
    try:
        return bytes.fromhex("".join(value.split()))
    except ValueError as exc:
        raise SchemaError(f"{field} contains invalid hex: {exc}") from exc


def _parse_b64(value, field):
    if not isinstance(value, str):
        raise SchemaError(f"{field} must be a base64 string")
    try:
        return base64.b64decode(value, validate=True)
    except Exception as exc:
        raise SchemaError(f"{field} contains invalid base64: {exc}") from exc


def _check_size(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SchemaError(f"{field} must be an integer >= 1")
    return value


def _check_extensions(value):
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise SchemaError("extensions must be a list of strings")
    if len(value) != len(set(value)):
        raise SchemaError(f"duplicate extension entries: {value!r}")
    for name in value:
        if name != PERMESSAGE_DEFLATE:
            raise SchemaError(f"unknown extension: {name!r}")
    return value


def evaluate_operation(item):
    _require_dict(item)
    op = item.get("op")
    if op == "decode":
        has_hex, has_b64 = "raw_hex" in item, "raw_b64" in item
        if has_hex == has_b64:
            raise SchemaError("decode requires exactly one of raw_hex or raw_b64")
        chunks = [_parse_hex(item["raw_hex"], "raw_hex")] if has_hex \
            else [_parse_b64(item["raw_b64"], "raw_b64")]
    elif op == "decode_chunks":
        has_hex, has_b64 = "chunks_hex" in item, "chunks_b64" in item
        if has_hex == has_b64:
            raise SchemaError(
                "decode_chunks requires exactly one of chunks_hex or chunks_b64"
            )
        field = "chunks_hex" if has_hex else "chunks_b64"
        raw_chunks = item[field]
        if not isinstance(raw_chunks, list) or not raw_chunks:
            raise SchemaError(f"{field} must be a non-empty list")
        if not all(isinstance(c, str) for c in raw_chunks):
            raise SchemaError(f"{field} entries must be strings")
        chunks = (
            [_parse_hex(c, field) for c in raw_chunks] if has_hex
            else [_parse_b64(c, field) for c in raw_chunks]
        )
    else:
        raise SchemaError(f"unknown op: {op!r}")

    extensions = _check_extensions(item["extensions"]) if "extensions" in item else []
    max_frame_payload = _check_size(
        item["max_frame_payload"], "max_frame_payload"
    ) if "max_frame_payload" in item else 65536
    max_message_size = _check_size(
        item["max_message_size"], "max_message_size"
    ) if "max_message_size" in item else 1048576
    require_eof = item.get("require_eof_complete", True)
    if not isinstance(require_eof, bool):
        raise SchemaError("require_eof_complete must be a boolean")

    dec = WebSocketFrameDecoder(extensions, max_frame_payload, max_message_size)
    try:
        for ch in chunks:
            dec.feed(ch)
        out = dec.finish(require_eof)
        return {
            "op": op, "ok": True, "close_code": None, "error_code": None,
            "error": None, **out,
        }
    except WebSocketProtocolError as exc:
        return {
            "op": op, "ok": False, "close_code": exc.close_code,
            "error_code": exc.code, "error": str(exc),
            "frames": list(dec.frames), "events": list(dec.events),
        }


def evaluate_case(case, default_name="case"):
    name = case.get("name", default_name) if isinstance(case, dict) else default_name
    try:
        if not isinstance(case, dict):
            raise SchemaError("case must be a JSON object")
        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise SchemaError("operations must be a non-empty list")
        return {
            "name": name, "valid": True, "error": None,
            "results": [evaluate_operation(o) for o in operations],
        }
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
