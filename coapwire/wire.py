"""CoAP (RFC 7252) message codec and block-wise (RFC 7959) reassembly."""
import re

TYPES = ["CON", "NON", "ACK", "RST"]
EXT8_BASE = 13
EXT16_BASE = 256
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
    for number, value in raw:
        spec = KNOWN_OPTIONS.get(number)
        recognized = spec is not None and spec[0] <= len(value) <= spec[1]
        if recognized:
            kept.append((number, value))
        elif number & 1:
            raise Reject("BAD_OPTION")
    return kept


def decode(data):
    if len(data) < 4:
        raise Reject("TRUNCATED")
    if data[0] >> 6 != 1:
        raise Reject("BAD_VERSION")
    tkl = data[0] & 0x0F
    code = data[1]
    if len(data) < 4 + tkl:
        raise Reject("TRUNCATED")
    if code == 0 and len(data) != 4 + tkl:
        raise Reject("BAD_EMPTY")
    if code >> 5 in (1, 6, 7):
        raise Reject("BAD_CODE")
    pos = 4 + tkl
    number = 0
    raw = []
    payload = b""
    while pos < len(data):
        head = data[pos]
        pos += 1
        if head == PAYLOAD_MARKER:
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
    if value < EXT8_BASE:
        return value, b""
    if value < EXT16_BASE:
        return 13, bytes([value - EXT8_BASE])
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


def reassemble(kind, parts):
    number = OPT_BLOCK1 if kind == "block1" else OPT_BLOCK2
    buf = bytearray()
    done = False
    for index, part in enumerate(parts):
        msg = decode(part)
        opts = msg["options"]
        block = [o for o in opts if o["number"] == number]
        if not block:
            raise Reject("BAD_BLOCK")
        value = _uint(block[0]["value"])
        szx, more, num = value & 0x07, (value >> 3) & 1, value >> 4
        if szx == 7:
            raise Reject("BAD_BLOCK")
        if done:
            raise Reject("EXTRA_BLOCK")
        size = 1 << (szx + 4)
        if num != index:
            raise Reject("OUT_OF_ORDER")
        payload = bytes.fromhex(msg["payload"])
        if (more and len(payload) != size) or len(payload) > size:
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
