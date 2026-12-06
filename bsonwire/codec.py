"""BSON document encoding and decoding."""
import struct


class SchemaError(ValueError):
    """The input file does not follow the documented layout."""


class BsonError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _cstr(text):
    return text.encode("utf-8") + b"\x00"


def encode_value(value):
    if isinstance(value, dict):
        if len(value) == 1:
            key = next(iter(value))
            spec = value[key]
            if key == "$oid":
                return 0x07, bytes.fromhex(spec)
            if key == "$date":
                return 0x09, struct.pack("<Q", spec)
            if key == "$timestamp":
                return 0x11, struct.pack("<II", spec["t"], spec["i"])
            if key == "$binary":
                data = bytes.fromhex(spec["hex"])
                return 0x05, struct.pack("<i", len(data)) + bytes([spec["subtype"]]) + data
            if key == "$regex":
                return 0x0B, _cstr(spec["pattern"]) + _cstr(spec["options"])
        return 0x03, encode_document(value)
    if isinstance(value, list):
        return 0x04, encode_document({str(i): v for i, v in enumerate(value)})
    if isinstance(value, str):
        data = value.encode("utf-8")
        return 0x02, struct.pack("<i", len(data) + 1) + data + b"\x00"
    if isinstance(value, int):
        if abs(value) < 2 ** 31:
            return 0x10, struct.pack("<i", value)
        return 0x12, struct.pack("<q", value)
    if isinstance(value, bool):
        return 0x08, b"\x01" if value else b"\x00"
    if isinstance(value, float):
        return 0x01, struct.pack("<d", value)
    if value is None:
        return 0x0A, b""
    raise BsonError("INVALID_VALUE")


def encode_document(doc):
    body = b""
    for key, value in doc.items():
        kind, payload = encode_value(value)
        body += bytes([kind]) + _cstr(key) + payload
    return struct.pack("<i", len(body) + 5) + body + b"\x00"


def _read_cstr(buf, pos):
    end = buf.index(b"\x00", pos)
    return buf[pos:end].decode("utf-8", "replace"), end + 1


def decode_document(buf, pos=0):
    size = struct.unpack_from("<i", buf, pos)[0]
    if size < 5:
        raise BsonError("LENGTH_MISMATCH")
    end = pos + size - 1
    pos += 4
    out = {}
    while pos < end:
        kind = buf[pos]
        key, pos = _read_cstr(buf, pos + 1)
        if kind in (0x03, 0x04):
            inner = decode_document(buf, pos)
            pos += struct.unpack_from("<i", buf, pos)[0]
            out[key] = list(inner.values()) if kind == 0x04 else inner
        elif kind == 0x02:
            n = struct.unpack_from("<i", buf, pos)[0]
            out[key] = buf[pos + 4:pos + 4 + n].split(b"\x00")[0].decode("utf-8", "replace")
            pos += 4 + n
        elif kind in (0x01, 0x09, 0x11, 0x12):
            fmt = {0x01: "<d", 0x09: "<Q", 0x11: "<II", 0x12: "<q"}[kind]
            vals = struct.unpack_from(fmt, buf, pos)
            pos += 8
            out[key] = {0x09: lambda: {"$date": vals[0]}, 0x11: lambda: {"$timestamp": {"t": vals[0], "i": vals[1]}}}.get(
                kind, lambda: vals[0])()
        elif kind == 0x10:
            out[key] = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        elif kind == 0x08:
            out[key] = buf[pos] != 0
            pos += 1
        elif kind == 0x0A:
            out[key] = None
        elif kind == 0x07:
            out[key] = {"$oid": buf[pos:pos + 12].hex()}
            pos += 12
        elif kind == 0x05:
            n = struct.unpack_from("<i", buf, pos)[0]
            out[key] = {"$binary": {"subtype": buf[pos + 4], "hex": buf[pos + 5:pos + 5 + n].hex()}}
            pos += 5 + n
        elif kind == 0x0B:
            pattern, pos = _read_cstr(buf, pos)
            flags, pos = _read_cstr(buf, pos)
            out[key] = {"$regex": {"pattern": pattern, "options": flags}}
        else:
            raise BsonError("UNKNOWN_TYPE")
    return out


def run_case(case):
    try:
        if case["op"] == "encode":
            return {"id": case["id"], "ok": True, "hex": encode_document(case["value"]).hex()}
        return {"id": case["id"], "ok": True, "value": decode_document(bytes.fromhex(case["hex"]))}
    except BsonError as exc:
        return {"id": case["id"], "ok": False, "error": exc.code}
    except (struct.error, IndexError):
        return {"id": case["id"], "ok": False, "error": "TRUNCATED_INPUT"}


def evaluate_case(payload):
    if not isinstance(payload, dict) or not payload.get("name"):
        raise SchemaError("name must be a non-empty string")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise SchemaError("cases must be a non-empty array")
    for case in cases:
        if not isinstance(case, dict) or case.get("op") not in ("encode", "decode"):
            raise SchemaError("each case needs op encode or decode")
    return {"name": payload["name"], "valid": True, "error": None, "results": [run_case(c) for c in cases]}
