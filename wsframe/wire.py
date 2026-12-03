"""Basic WebSocket frame wire parsing."""
import struct

OPCODE_NAMES = {0x0: "continuation", 0x1: "text", 0x2: "binary", 0x8: "close", 0x9: "ping", 0xA: "pong"}


class WebSocketProtocolError(ValueError):
    """Protocol error with WebSocket close code."""

    def __init__(self, close_code, code, message):
        super().__init__(message)
        self.close_code = close_code
        self.code = code


def is_valid_close_code(code):
    return isinstance(code, int) and not isinstance(code, bool) and 0 <= code <= 65535


def validate_close_payload(payload):
    if len(payload) < 2:
        return None, ""
    code = struct.unpack("!H", payload[:2])[0]
    reason = payload[2:].decode("utf-8", errors="replace")
    return code, reason


def decode_single_frame(buf, extensions=(), max_frame_payload=65536):
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    fin, rsv1, rsv2, rsv3 = bool(b0 & 0x80), bool(b0 & 0x40), bool(b0 & 0x20), bool(b0 & 0x10)
    opcode, masked, len7 = b0 & 0x0F, bool(b1 & 0x80), b1 & 0x7F
    pos = 2
    if len7 < 126:
        plen = len7
    elif len7 == 126:
        if len(buf) < 4:
            return None
        plen = struct.unpack("!H", buf[2:4])[0]
        pos = 4
    else:
        if len(buf) < 10:
            return None
        plen = struct.unpack("!Q", buf[2:10])[0]
        pos = 10
    key_len = 4 if masked else 0
    end = pos + key_len + plen
    if len(buf) < end:
        return None
    raw = buf[pos + key_len : end]
    if masked:
        key = buf[pos : pos + 4]
        payload = bytes(b ^ key[i & 3] for i, b in enumerate(raw))
    else:
        payload = bytes(raw)
    frame = {
        "fin": fin, "rsv1": rsv1, "rsv2": rsv2, "rsv3": rsv3,
        "opcode": opcode, "opcode_name": OPCODE_NAMES.get(opcode, "unknown"),
        "masked": masked, "payload_len": plen, "payload_hex": payload.hex(),
    }
    return frame, payload, end
