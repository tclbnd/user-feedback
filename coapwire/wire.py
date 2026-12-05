"""CoAP (RFC 7252) message codec and block-wise (RFC 7959) reassembly."""
import re

TYPES = ["CON", "NON", "ACK", "RST"]
# RFC 7252 §3.1 option extensions: a nibble of 13 adds an 8-bit extension
# (value = 13 + ext8); a nibble of 14 adds a 16-bit extension on top of the
# 13 base plus the 256 range that the 8-bit form could not cover, i.e.
# value = 13 + 256 + ext16 = 269 + ext16.
EXT8_BASE = 13
EXT16_BASE = 269
MAX_TOKEN_LENGTH = 8
PAYLOAD_MARKER = 0xFF
# number: (min_len, max_len, repeatable)
KNOWN_OPTIONS = {
    1: (0, 8, True), 3: (1, 255, False), 4: (1, 8, True), 5: (0, 0, False),
    7: (0, 2, False), 8: (0, 255, True), 11: (0, 255, True), 12: (0, 2, False),
    14: (0, 4, False), 15: (0, 255, True), 17: (0, 2, False), 20: (0, 255, True),
    23: (0, 3, False), 27: (0, 3, False), 28: (0, 4, False), 35: (1, 1034, False),
    39: (1, 255, False), 60: (0, 4, False),
}
OPT_ETAG, OPT_BLOCK2, OPT_BLOCK1 = 4, 23, 27
HEX = re.compile(r"^(?:[0-9a-fA-F]{2})*$")
CODE = re.compile(r"^([0-7])\.([0-3][0-9])$")


class CoapError(Exception):
    """Schema level problem with an input file."""


class Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _hex(value, what):
    if not isinstance(value, str) or not HEX.match(value):
        raise CoapError(f"{what} must be an even-length hex string")
    return bytes.fromhex(value)


def _ext(nibble, data, pos):
    if nibble == 13:
        if pos + 1 > len(data):
            raise Reject("TRUNCATED")
        return EXT8_BASE + data[pos], pos + 1
    if nibble == 14:
        if pos + 2 > len(data):
            raise Reject("TRUNCATED")
        return EXT16_BASE + int.from_bytes(data[pos:pos + 2], "big"), pos + 2
    return nibble, pos


def _filter_options(raw):
    kept = []
    nonrepeatable_seen = set()
    for number, value in raw:
        spec = KNOWN_OPTIONS.get(number)
        if spec is None:
            # RFC 7252 §5.4.1: odd option numbers are critical.  An unknown
            # critical option makes the message unusable; unknown even
            # (elective) options are simply skipped.
            if number & 1:
                raise Reject("BAD_OPTION")
            continue
        min_len, max_len, repeatable = spec
        if not (min_len <= len(value) <= max_len):  # RFC 7252 §5.4.3
            raise Reject("BAD_OPTION")
        if not repeatable:  # RFC 7252 §5.4.5: no duplicates for these options
            if number in nonrepeatable_seen:
                raise Reject("BAD_OPTION")
            nonrepeatable_seen.add(number)
        kept.append((number, value))
    return kept


def _parse_options(data, pos):
    """Parse the option section; return ``(raw_options, payload)``.

    Wire-level problems (truncated extensions/values, reserved nibbles,
    option number overflow, a payload marker without any payload bytes)
    raise ``Reject``.  Semantic validation (known-option length ranges and
    duplicate non-repeatable options) happens in :func:`_filter_options`.
    """
    number = 0
    raw = []
    payload = b""
    while pos < len(data):
        head = data[pos]
        pos += 1
        if head == PAYLOAD_MARKER:
            # A bare 0xFF at the very end declares an empty payload via the
            # marker, which RFC 7252 does not permit as a valid framing.
            if pos == len(data):
                raise Reject("BAD_PAYLOAD_MARKER")
            payload = data[pos:]
            break
        delta, length = head >> 4, head & 0x0F
        if delta == 15 or length == 15:
            raise Reject("BAD_OPTION")
        delta, pos = _ext(delta, data, pos)
        length, pos = _ext(length, data, pos)
        number += delta
        if number > 0xFFFF:
            raise Reject("BAD_OPTION")
        if pos + length > len(data):
            raise Reject("TRUNCATED")
        raw.append((number, data[pos:pos + length]))
        pos += length
    return raw, payload


def decode(data):
    if isinstance(data, str):
        data = bytes.fromhex(data)
    if len(data) < 4:
        raise Reject("TRUNCATED")
    if data[0] >> 6 != 1:
        raise Reject("BAD_VERSION")
    tkl = data[0] & 0x0F
    code = data[1]
    # RFC 7252 §3: the Token Length is 0..8; values 9..15 are reserved.
    if tkl > MAX_TOKEN_LENGTH:
        raise Reject("BAD_TOKEN_LENGTH")
    if len(data) < 4 + tkl:
        raise Reject("TRUNCATED")
    # RFC 7252 §4.1: an Empty message (code 0.00) has no Token, Options or
    # Payload, so its total length is exactly the 4-byte header (TKL = 0).
    if code == 0 and (tkl != 0 or len(data) != 4 + tkl):
        raise Reject("BAD_EMPTY")
    if code >> 5 in (1, 6, 7):
        raise Reject("BAD_CODE")
    raw, payload = _parse_options(data, 4 + tkl)
    options = _filter_options(raw)
    return {
        "type": TYPES[(data[0] >> 4) & 0x03],
        "code": f"{code >> 5}.{code & 0x1F:02d}",
        "mid": int.from_bytes(data[2:4], "big"),
        "token": data[4:4 + tkl].hex(),
        "options": [{"number": n, "value": v.hex()} for n, v in options],
        "payload": payload.hex(),
    }


def _nibble(value):
    # Shortest RFC 7252 §3.1 form: 0..12 inline; 13..268 use the 8-bit
    # extension (value - 13); 269.. use the 16-bit extension
    # (value - 269).
    if value <= EXT8_BASE - 1:
        return value, b""
    if value <= EXT8_BASE + 0xFF:
        return EXT8_BASE, bytes([value - EXT8_BASE])
    return 14, (value - EXT16_BASE).to_bytes(2, "big")


def encode(message):
    if not isinstance(message, dict):
        raise CoapError("message must be an object")
    mtype = message.get("type")
    if mtype not in TYPES:
        raise CoapError("type must be CON, NON, ACK or RST")
    m = CODE.match(message.get("code") or "") if isinstance(message.get("code"), str) else None
    if not m or int(m.group(2)) > 31:
        raise CoapError("code must look like c.dd with detail 00..31")
    mid = message.get("mid")
    if not isinstance(mid, int) or isinstance(mid, bool) or not 0 <= mid <= 0xFFFF:
        raise CoapError("mid must be an integer 0..65535")
    token = _hex(message.get("token", ""), "token")
    if len(token) > 15:
        raise CoapError("token too long")
    options = message.get("options", [])
    if not isinstance(options, list):
        raise CoapError("options must be a list")
    items = []
    for opt in options:
        if not isinstance(opt, dict) or not isinstance(opt.get("number"), int) or isinstance(opt.get("number"), bool):
            raise CoapError("option needs an integer number")
        if not 1 <= opt["number"] <= 0xFFFF:
            raise CoapError("option number out of range")
        value = _hex(opt.get("value", ""), "option value")
        if len(value) > 65804:
            raise CoapError("option value too long")
        items.append((opt["number"], value))
    items.sort(key=lambda item: item[0])
    payload = _hex(message.get("payload", ""), "payload")
    out = bytearray([0x40 | (TYPES.index(mtype) << 4) | len(token),
                     (int(m.group(1)) << 5) | int(m.group(2))])
    out += mid.to_bytes(2, "big") + token
    last = 0
    for number, value in items:
        dn, dext = _nibble(number - last)
        ln, lext = _nibble(len(value))
        out += bytes([(dn << 4) | ln]) + dext + lext + value
        last = number
    if payload:
        out += bytes([PAYLOAD_MARKER]) + payload
    decode(bytes(out))
    return out.hex()


def _uint(value_hex):
    return int(value_hex, 16) if value_hex else 0


def _block_fields(value):
    """Decode a Block option unsigned integer per RFC 7959 §2.2."""
    szx = value & 0x07
    more = (value >> 3) & 1
    num = value >> 4
    return szx, more, num


def _etag_value(message):
    etags = [o["value"] for o in message["options"] if o["number"] == OPT_ETAG]
    # A missing ETag participates in the comparison as the empty value.
    return etags[0] if etags else ""


def reassemble(kind, parts):
    number = OPT_BLOCK1 if kind == "block1" else OPT_BLOCK2
    buf = bytearray()
    expected_etag = None
    done = False
    for part in parts:
        if isinstance(part, str):
            part = bytes.fromhex(part)
        elif not isinstance(part, (bytes, bytearray)):
            raise CoapError("parts must be hex strings or bytes")
        msg = decode(bytes(part))
        opts = msg["options"]
        block = [o for o in opts if o["number"] == number]
        if not block:
            raise Reject("BAD_BLOCK")
        szx, more, num = _block_fields(_uint(block[0]["value"]))
        if szx == 7:  # RFC 7959 §2.2: SZX=7 is reserved
            raise Reject("BAD_BLOCK")
        if done:
            raise Reject("EXTRA_BLOCK")
        if kind == "block2":
            etag = _etag_value(msg)
            if expected_etag is None:
                expected_etag = etag
            elif etag != expected_etag:
                raise Reject("ETAG_CHANGED")
        block_size = 1 << (szx + 4)
        # The block number is counted in units of THIS block's size
        # (RFC 7959 §2.2/§2.4): when the sender shrinks SZX mid-transfer the
        # NUM of the following blocks jumps to the finer granularity, so the
        # absolute offset num * block_size stays contiguous with the bytes
        # already reassembled.  Comparing against the arrival index with one
        # fixed size would reject exactly that legal size change.
        offset = num * block_size
        if offset != len(buf):
            raise Reject("OUT_OF_ORDER")
        payload = bytes.fromhex(msg["payload"])
        if (more and len(payload) != block_size) or len(payload) > block_size:
            raise Reject("BLOCK_SIZE_MISMATCH")
        buf += payload
        done = not more
    if not done:
        raise Reject("INCOMPLETE")
    return {"payload": buf.hex(), "size": len(buf), "blocks": len(parts)}


def _run(op):
    kind = op.get("op")
    if kind == "decode":
        return {"message": decode(_hex(op.get("hex"), "hex"))}
    if kind == "encode":
        return {"hex": encode(op.get("message"))}
    if kind == "reassemble":
        if op.get("block") not in ("block1", "block2"):
            raise CoapError("block must be block1 or block2")
        parts = op.get("parts")
        if not isinstance(parts, list) or not parts:
            raise CoapError("parts must be a non-empty list")
        return reassemble(op["block"], [_hex(p, "part") for p in parts])
    raise CoapError(f"unknown op: {kind!r}")


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise CoapError("top level must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise CoapError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise CoapError("operations must be a non-empty list")
    results = []
    for op in ops:
        if not isinstance(op, dict):
            raise CoapError("operation must be an object")
        try:
            body = _run(op)
            results.append({"op": op["op"], "ok": True, "error_code": None, **body})
        except Reject as exc:
            results.append({"op": op["op"], "ok": False, "error_code": exc.code})
    return {"name": name, "valid": True, "error": None, "results": results}
