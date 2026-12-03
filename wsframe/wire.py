"""RFC 6455 WebSocket frame wire parsing and per-frame validation.

Only rules that can be decided from a single frame live here (client masking,
minimal length encoding, reserved bits, opcode validity, control frame shape).
Stateful fragmentation rules and incremental UTF-8 checks live in ``stream``.
"""
import struct

OPCODE_NAMES = {0x0: "continuation", 0x1: "text", 0x2: "binary",
                0x8: "close", 0x9: "ping", 0xA: "pong"}

DATA_OPCODES = frozenset((0x1, 0x2))
CONTROL_OPCODES = frozenset((0x8, 0x9, 0xA))

PERMESSAGE_DEFLATE = "permessage_deflate"


class WebSocketProtocolError(ValueError):
    """Protocol error carrying the RFC 6455 close code and a stable error code."""

    def __init__(self, close_code, code, message):
        super().__init__(message)
        self.close_code = close_code
        self.code = code


def _protocol_error(close_code, code, message):
    return WebSocketProtocolError(close_code, code, message)


def is_valid_close_code(code):
    """Return True only for status codes permitted on the wire by RFC 6455 §7.4."""
    if not isinstance(code, int) or isinstance(code, bool):
        return False
    if 1000 <= code <= 1003:
        return True
    if 1007 <= code <= 1014:
        return True
    if 3000 <= code <= 4999:
        return True
    return False


def validate_close_payload(payload):
    """Validate a Close frame payload (RFC 6455 §5.5.1, §7.4).

    Returns ``(code, reason)`` where ``code`` is ``None`` and ``reason`` is ``""``
    for an empty payload. Raises :class:`WebSocketProtocolError` for a 1-byte
    payload, a reserved/unknown status code, or a non-UTF-8 reason.
    """
    if len(payload) == 0:
        return None, ""
    if len(payload) == 1:
        raise _protocol_error(
            1002, "INVALID_CLOSE_PAYLOAD",
            "close frame payload of length 1 is invalid (status code needs 2 bytes)",
        )
    code = struct.unpack("!H", payload[:2])[0]
    if not is_valid_close_code(code):
        raise _protocol_error(
            1002, "INVALID_CLOSE_CODE",
            f"close status code {code} is reserved or outside the allowed ranges",
        )
    try:
        reason = bytes(payload[2:]).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _protocol_error(
            1007, "INVALID_UTF8", f"close reason is not valid UTF-8: {exc}"
        ) from exc
    return code, reason


def decode_single_frame(buf, extensions=(), max_frame_payload=65536):
    """Parse one frame from the front of ``buf``.

    Returns ``(frame, payload, consumed_bytes)`` once a complete frame is
    available, or ``None`` when more bytes are required. Wire-level protocol
    violations raise :class:`WebSocketProtocolError`; fragmentation state is
    handled by :class:`wsframe.stream.WebSocketFrameDecoder`.
    """
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    fin = bool(b0 & 0x80)
    rsv1 = bool(b0 & 0x40)
    rsv2 = bool(b0 & 0x20)
    rsv3 = bool(b0 & 0x10)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    len7 = b1 & 0x7F
    pos = 2

    if len7 < 126:
        plen = len7
    elif len7 == 126:
        if len(buf) < 4:
            return None
        plen = struct.unpack("!H", buf[2:4])[0]
        if plen < 126:
            raise _protocol_error(
                1002, "NON_MINIMAL_LENGTH",
                f"16-bit payload length {plen} must be encoded with the 7-bit form",
            )
        pos = 4
    else:
        if len(buf) < 10:
            return None
        plen = struct.unpack("!Q", buf[2:10])[0]
        if plen & (1 << 63):
            raise _protocol_error(
                1002, "INVALID_EXTENDED_LENGTH",
                "the most significant bit of the 64-bit payload length must be zero",
            )
        if plen < 65536:
            raise _protocol_error(
                1002, "NON_MINIMAL_LENGTH",
                f"64-bit payload length {plen} must be encoded with the 16-bit form",
            )
        pos = 10

    # RFC 6455 §5.1: frames sent by a client to a server MUST be masked.
    if not masked:
        raise _protocol_error(
            1002, "UNMASKED_CLIENT_FRAME",
            "client frames must set MASK=1 and carry a 4-byte masking key",
        )

    # Reject an oversized declared length as soon as the header is known, so a
    # malicious huge length never forces buffering of the whole payload.
    if plen > max_frame_payload:
        raise _protocol_error(
            1009, "MESSAGE_TOO_BIG",
            f"frame payload length {plen} exceeds limit {max_frame_payload}",
        )

    end = pos + 4 + plen
    if len(buf) < end:
        return None
    key = bytes(buf[pos:pos + 4])
    raw = bytes(buf[pos + 4:end])
    payload = bytes(b ^ key[i & 3] for i, b in enumerate(raw))

    if opcode not in OPCODE_NAMES:
        raise _protocol_error(
            1002, "UNKNOWN_OPCODE", f"opcode 0x{opcode:X} is not defined by RFC 6455"
        )

    # RFC 6455 §5.2 / RFC 7692: RSV2/RSV3 are never negotiable here; RSV1 is the
    # permessage-deflate compression bit, allowed only on a data message's first
    # frame and only when the extension was negotiated.
    if rsv2 or rsv3:
        raise _protocol_error(
            1002, "RESERVED_RSV_BITS",
            "RSV2 and RSV3 must be zero without a negotiated extension defining them",
        )
    if rsv1 and (
        PERMESSAGE_DEFLATE not in tuple(extensions) or opcode not in DATA_OPCODES
    ):
        raise _protocol_error(
            1002, "RESERVED_RSV_BITS",
            "RSV1=1 is only allowed on the first frame of a data message "
            "when permessage_deflate is negotiated",
        )

    # RFC 6455 §5.5: control frames are never fragmented and carry <= 125 bytes.
    if opcode in CONTROL_OPCODES:
        if not fin:
            raise _protocol_error(
                1002, "FRAGMENTED_CONTROL_FRAME",
                f"control frame {OPCODE_NAMES[opcode]} must have FIN=1",
            )
        if plen > 125:
            raise _protocol_error(
                1002, "CONTROL_FRAME_TOO_LARGE",
                f"control frame payload of {plen} bytes exceeds the 125-byte limit",
            )

    frame = {
        "fin": fin, "rsv1": rsv1, "rsv2": rsv2, "rsv3": rsv3,
        "opcode": opcode, "opcode_name": OPCODE_NAMES[opcode],
        "masked": masked, "payload_len": plen, "payload_hex": payload.hex(),
    }
    return frame, payload, end
