"""BSON 1.1 document encoding, decoding and validation.

Pure standard-library implementation following https://bsonspec.org/spec.html:
all integers and lengths are little-endian.  Every malformed or unsupported
input raises :class:`BsonError` carrying one of the error codes documented in
the project README; raw ``struct``/index failures are never leaked out.
"""
import math
import struct

INT32_MIN = -(2 ** 31)
INT32_MAX = 2 ** 31 - 1
INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1
UINT32_MAX = 2 ** 32 - 1

VALID_SUBTYPES = set(range(0x00, 0x0A)) | set(range(0x80, 0x100))
REGEX_OPTION_CHARS = set("ilmsux")

DEFAULT_MAX_DEPTH = 32


class SchemaError(ValueError):
    """The input file does not follow the documented layout."""


class BsonError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------
# Encoding
# --------------------------------------------------------------------------

def _cstr(text):
    """Encode ``text`` as a BSON cstring (UTF-8 followed by a NUL byte)."""
    if not isinstance(text, str) or "\x00" in text:
        raise BsonError("INVALID_CSTRING")
    try:
        return text.encode("utf-8") + b"\x00"
    except UnicodeEncodeError as exc:  # pragma: no cover - surrogate input
        raise BsonError("INVALID_CSTRING") from exc


def _pack_int64(value):
    if not isinstance(value, int) or isinstance(value, bool):
        raise BsonError("INVALID_VALUE")
    if not INT64_MIN <= value <= INT64_MAX:
        raise BsonError("INT_OVERFLOW")
    return struct.pack("<q", value)


def _uint32(value):
    if not isinstance(value, int) or isinstance(value, bool):
        raise BsonError("INVALID_VALUE")
    if not 0 <= value <= UINT32_MAX:
        raise BsonError("INT_OVERFLOW")
    return value


def _check_regex_options(options, strict):
    if not isinstance(options, str):
        raise BsonError("INVALID_REGEX")
    if any(ch not in REGEX_OPTION_CHARS or ch == "\x00" for ch in options):
        raise BsonError("INVALID_REGEX")
    if strict and (len(set(options)) != len(options)
                   or list(options) != sorted(options)):
        raise BsonError("INVALID_REGEX")


def _encode_special(key, spec, strict):
    if key == "$oid":
        if not isinstance(spec, str) or len(spec) != 24:
            raise BsonError("INVALID_OBJECTID")
        try:
            data = bytes.fromhex(spec)
        except ValueError as exc:
            raise BsonError("INVALID_OBJECTID") from exc
        if data.hex() != spec:
            # bytes.fromhex accepts uppercase; the mapping requires lowercase.
            raise BsonError("INVALID_OBJECTID")
        return 0x07, data
    if key == "$date":
        # Signed 64-bit epoch milliseconds.
        return 0x09, _pack_int64(spec)
    if key == "$timestamp":
        if not isinstance(spec, dict) or set(spec) != {"t", "i"}:
            raise BsonError("INVALID_VALUE")
        return 0x11, struct.pack("<II", _uint32(spec["t"]),
                                 _uint32(spec["i"]))
    if key == "$binary":
        if not isinstance(spec, dict) or set(spec) != {"subtype", "hex"}:
            raise BsonError("INVALID_BINARY")
        subtype = spec["subtype"]
        if (not isinstance(subtype, int) or isinstance(subtype, bool)
                or subtype not in VALID_SUBTYPES):
            raise BsonError("INVALID_BINARY")
        hex_text = spec["hex"]
        if not isinstance(hex_text, str) or len(hex_text) % 2:
            raise BsonError("INVALID_BINARY")
        try:
            data = bytes.fromhex(hex_text)
        except ValueError as exc:
            raise BsonError("INVALID_BINARY") from exc
        if subtype == 0x02:
            # BSON 1.1 "old" binary: payload carries an inner int32 length.
            # The outer length counts the inner length prefix plus the data
            # bytes (the subtype byte sits outside that count).
            payload = struct.pack("<i", len(data) + 4) + bytes([subtype])
            payload += struct.pack("<i", len(data))
        else:
            payload = struct.pack("<i", len(data)) + bytes([subtype])
        return 0x05, payload + data
    if key == "$regex":
        if not isinstance(spec, dict) or set(spec) != {"pattern", "options"}:
            raise BsonError("INVALID_REGEX")
        _check_regex_options(spec["options"], strict)
        return 0x0B, _cstr(spec["pattern"]) + _cstr(spec["options"])
    raise BsonError("INVALID_VALUE")


def encode_value(value, strict=False, depth=1, max_depth=DEFAULT_MAX_DEPTH):
    # bool must be checked before int (bool is an int subclass).
    if isinstance(value, bool):
        return 0x08, b"\x01" if value else b"\x00"
    if value is None:
        return 0x0A, b""
    if isinstance(value, dict):
        if len(value) == 1:
            key = next(iter(value))
            if key in ("$oid", "$date", "$timestamp", "$binary", "$regex"):
                return _encode_special(key, value[key], strict)
        return 0x03, encode_document(value, strict, depth, max_depth)
    if isinstance(value, list):
        return 0x04, encode_document(
            {str(i): item for i, item in enumerate(value)},
            strict, depth, max_depth)
    if isinstance(value, str):
        if "\x00" in value:
            raise BsonError("INVALID_STRING")
        data = value.encode("utf-8")
        return 0x02, struct.pack("<i", len(data) + 1) + data + b"\x00"
    if isinstance(value, int):
        # Shortest type that fits: int32 for the full signed 32-bit range.
        if INT32_MIN <= value <= INT32_MAX:
            return 0x10, struct.pack("<i", value)
        if INT64_MIN <= value <= INT64_MAX:
            return 0x12, struct.pack("<q", value)
        raise BsonError("INT_OVERFLOW")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise BsonError("INVALID_DOUBLE")
        return 0x01, struct.pack("<d", value)
    raise BsonError("INVALID_VALUE")


def encode_document(doc, strict=False, depth=1, max_depth=DEFAULT_MAX_DEPTH):
    if not isinstance(doc, dict):
        raise BsonError("INVALID_VALUE")
    if depth > max_depth:
        raise BsonError("MAX_DEPTH_EXCEEDED")
    body = b""
    seen = set()
    for key, value in doc.items():
        if strict:
            if key in seen:
                raise BsonError("DUPLICATE_KEY")
            seen.add(key)
        kind, payload = encode_value(value, strict, depth + 1, max_depth)
        body += bytes([kind]) + _cstr(key) + payload
    return struct.pack("<i", len(body) + 5) + body + b"\x00"


# --------------------------------------------------------------------------
# Decoding
# --------------------------------------------------------------------------

def _need(buf, pos, size):
    """Return ``buf[pos:pos+size]`` or raise TRUNCATED_INPUT on a short read."""
    if size < 0 or pos < 0 or pos + size > len(buf):
        raise BsonError("TRUNCATED_INPUT")
    return buf[pos:pos + size]


def _read_cstr(buf, pos, limit=None):
    if limit is None:
        limit = len(buf)
    segment = buf[pos:limit]
    try:
        rel = segment.index(b"\x00")
    except ValueError as exc:
        raise BsonError("TRUNCATED_INPUT") from exc
    raw = segment[:rel]
    try:
        return raw.decode("utf-8"), pos + rel + 1
    except UnicodeDecodeError as exc:
        raise BsonError("INVALID_CSTRING") from exc


def _read_string(buf, pos):
    (n,) = struct.unpack("<i", _need(buf, pos, 4))
    if n <= 0:
        raise BsonError("LENGTH_MISMATCH")
    raw = _need(buf, pos + 4, n)
    # A missing or misplaced terminator is a framing error and must be
    # reported as LENGTH_MISMATCH before any content-level checks.
    if raw[-1] != 0:
        raise BsonError("LENGTH_MISMATCH")
    data = raw[:-1]
    if b"\x00" in data:
        raise BsonError("INVALID_STRING")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BsonError("INVALID_STRING") from exc
    return text, pos + 4 + n


def _parse_document(buf, pos, depth, strict, max_depth):
    if depth > max_depth:
        raise BsonError("MAX_DEPTH_EXCEEDED")
    (size,) = struct.unpack("<i", _need(buf, pos, 4))
    if size < 5:
        raise BsonError("LENGTH_MISMATCH")
    _need(buf, pos, size)
    end = pos + size
    if buf[end - 1] != 0:
        raise BsonError("LENGTH_MISMATCH")
    cursor = pos + 4
    out = {}
    seen = set()
    while cursor < end - 1:
        kind = _need(buf, cursor, 1)[0]
        cursor += 1
        key, cursor = _read_cstr(buf, cursor, end)
        if cursor >= end:
            raise BsonError("LENGTH_MISMATCH")
        if strict and key in seen:
            raise BsonError("DUPLICATE_KEY")
        seen.add(key)
        cursor = _parse_element(buf, cursor, kind, end, key, out, depth,
                                strict, max_depth)
        if cursor > end:
            raise BsonError("LENGTH_MISMATCH")
    if cursor != end - 1:
        raise BsonError("LENGTH_MISMATCH")
    return out, end


def _parse_element(buf, pos, kind, end, key, out, depth, strict, max_depth):
    if kind == 0x01:  # double
        (value,) = struct.unpack("<d", _need(buf, pos, 8))
        if not math.isfinite(value):
            raise BsonError("INVALID_DOUBLE")
        out[key] = value
        return pos + 8
    if kind == 0x02:  # string
        value, pos = _read_string(buf, pos)
        out[key] = value
        return pos
    if kind in (0x03, 0x04):  # embedded document / array
        inner, pos = _parse_document(buf, pos, depth + 1, strict, max_depth)
        if kind == 0x04:
            for index, array_key in enumerate(inner):
                if array_key != str(index):
                    raise BsonError("INVALID_ARRAY_KEYS")
            out[key] = list(inner.values())
        else:
            out[key] = inner
        return pos
    if kind == 0x05:  # binary
        (n,) = struct.unpack("<i", _need(buf, pos, 4))
        if n < 0:
            raise BsonError("LENGTH_MISMATCH")
        subtype = _need(buf, pos + 4, 1)[0]
        if subtype not in VALID_SUBTYPES:
            raise BsonError("INVALID_BINARY")
        data = _need(buf, pos + 5, n)
        consumed = 5 + n
        if subtype == 0x02:
            # Legacy binary: int32 inner length prefix followed by the bytes.
            # The inner length counts the bytes that follow the prefix, so it
            # must equal the declared payload length minus the prefix itself.
            (inner_len,) = struct.unpack("<i", _need(buf, pos + 5, 4))
            if inner_len != n - 4:
                raise BsonError("LENGTH_MISMATCH")
            data = data[4:]
        out[key] = {"$binary": {"subtype": subtype, "hex": data.hex()}}
        return pos + consumed
    if kind == 0x07:  # ObjectId
        out[key] = {"$oid": _need(buf, pos, 12).hex()}
        return pos + 12
    if kind == 0x08:  # boolean
        flag = _need(buf, pos, 1)[0]
        if flag not in (0, 1):
            raise BsonError("INVALID_BOOL")
        out[key] = flag == 1
        return pos + 1
    if kind == 0x09:  # UTC datetime: signed int64 epoch milliseconds
        (value,) = struct.unpack("<q", _need(buf, pos, 8))
        out[key] = {"$date": value}
        return pos + 8
    if kind == 0x0A:  # null
        out[key] = None
        return pos
    if kind == 0x0B:  # regex
        pattern, pos = _read_cstr(buf, pos, end)
        options, pos = _read_cstr(buf, pos, end)
        if any(ch not in REGEX_OPTION_CHARS for ch in options):
            raise BsonError("INVALID_REGEX")
        if strict and (len(set(options)) != len(options)
                       or list(options) != sorted(options)):
            raise BsonError("INVALID_REGEX")
        out[key] = {"$regex": {"pattern": pattern,
                               "options": "".join(sorted(set(options)))}}
        return pos
    if kind == 0x10:  # int32
        (value,) = struct.unpack("<i", _need(buf, pos, 4))
        out[key] = value
        return pos + 4
    if kind == 0x11:  # timestamp: two uint32
        t, inc = struct.unpack("<II", _need(buf, pos, 8))
        out[key] = {"$timestamp": {"t": t, "i": inc}}
        return pos + 8
    if kind == 0x12:  # int64
        (value,) = struct.unpack("<q", _need(buf, pos, 8))
        out[key] = value
        return pos + 8
    raise BsonError("UNKNOWN_TYPE")


def decode_document(buf, pos=0, strict=False, max_depth=DEFAULT_MAX_DEPTH):
    if not isinstance(buf, (bytes, bytearray, memoryview)):
        raise BsonError("INVALID_VALUE")
    buf = bytes(buf)
    if len(buf) < 4:
        raise BsonError("TRUNCATED_INPUT")
    (size,) = struct.unpack_from("<i", buf, 0)
    if size < 5:
        raise BsonError("LENGTH_MISMATCH")
    if len(buf) < size:
        raise BsonError("TRUNCATED_INPUT")
    if len(buf) > size:
        raise BsonError("TRAILING_BYTES")
    out, end = _parse_document(buf, 0, 1, strict, max_depth)
    if end != len(buf):
        raise BsonError("TRAILING_BYTES")
    return out


# --------------------------------------------------------------------------
# Fixture runner and schema validation
# --------------------------------------------------------------------------

def run_case(case, strict=False, max_depth=DEFAULT_MAX_DEPTH):
    try:
        if case["op"] == "encode":
            return {"id": case["id"], "ok": True,
                    "hex": encode_document(case["value"], strict, 1,
                                           max_depth).hex()}
        return {"id": case["id"], "ok": True,
                "value": decode_document(bytes.fromhex(case["hex"]), 0,
                                         strict, max_depth)}
    except BsonError as exc:
        return {"id": case["id"], "ok": False, "error": exc.code}


def _validate_options(options):
    strict = False
    max_depth = DEFAULT_MAX_DEPTH
    if options is None:
        return strict, max_depth
    if not isinstance(options, dict):
        raise SchemaError("options must be an object")
    if "strict" in options:
        if not isinstance(options["strict"], bool):
            raise SchemaError("options.strict must be a boolean")
        strict = options["strict"]
    if "max_depth" in options:
        depth = options["max_depth"]
        if (not isinstance(depth, int) or isinstance(depth, bool)
                or not 1 <= depth <= 100):
            raise SchemaError("options.max_depth must be an integer 1-100")
        max_depth = depth
    return strict, max_depth


def evaluate_case(payload):
    if not isinstance(payload, dict) or not payload.get("name") \
            or not isinstance(payload.get("name"), str):
        raise SchemaError("name must be a non-empty string")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise SchemaError("cases must be a non-empty array")
    strict, max_depth = _validate_options(payload.get("options"))
    ids = set()
    for case in cases:
        if not isinstance(case, dict) or case.get("op") not in (
                "encode", "decode"):
            raise SchemaError("each case needs op encode or decode")
        if not case.get("id") or not isinstance(case.get("id"), str):
            raise SchemaError("each case needs a non-empty string id")
        if case["id"] in ids:
            raise SchemaError("case ids must be unique")
        ids.add(case["id"])
        if case["op"] == "encode":
            if "value" not in case or not isinstance(case["value"], dict):
                raise SchemaError("encode case value must be a document")
        else:
            hex_text = case.get("hex")
            if not isinstance(hex_text, str) or len(hex_text) % 2:
                raise SchemaError("decode case hex must be an even-length "
                                  "string")
            try:
                bytes.fromhex(hex_text)
            except ValueError as exc:
                raise SchemaError("decode case hex must be valid hex") from exc
    return {"name": payload["name"], "valid": True, "error": None,
            "results": [run_case(case, strict, max_depth) for case in cases]}
