"""gRPC framing and Protobuf v3 wire reader."""
import base64
import binascii
import struct
import zlib

DEFAULT_MAX_MESSAGE_BYTES = 1048576
_MAX_VARINT_BYTES = 10
_MAX_FIELD_NUMBER = (1 << 29) - 1
_RESERVED_FIELD_MIN = 19000
_RESERVED_FIELD_MAX = 19999

# Protobuf wire types.
_WT_VARINT = 0
_WT_FIXED64 = 1
_WT_LEN = 2
_WT_FIXED32 = 5

_WIRE_TYPE_FOR = {
    "int32": _WT_VARINT,
    "int64": _WT_VARINT,
    "uint32": _WT_VARINT,
    "uint64": _WT_VARINT,
    "sint32": _WT_VARINT,
    "sint64": _WT_VARINT,
    "bool": _WT_VARINT,
    "fixed64": _WT_FIXED64,
    "sfixed64": _WT_FIXED64,
    "double": _WT_FIXED64,
    "string": _WT_LEN,
    "bytes": _WT_LEN,
    "message": _WT_LEN,
    "fixed32": _WT_FIXED32,
    "sfixed32": _WT_FIXED32,
    "float": _WT_FIXED32,
}

_VARINT_TYPES = frozenset(
    ("int32", "int64", "uint32", "uint64", "sint32", "sint64", "bool")
)

# Packable repeated scalar types (wire type 2 carries a sequence of values).
_PACKABLE_TYPES = frozenset(_WIRE_TYPE_FOR) - frozenset(("string", "bytes", "message"))


class GrpcCodecError(ValueError):
    """Raised when frame or message decoding fails."""


def _read_varint(buf, pos):
    """Read a base-128 varint, enforcing the 10-byte / 64-bit limit."""
    start = pos
    val = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise GrpcCodecError(f"Truncated varint at offset {start}")
        if shift >= _MAX_VARINT_BYTES * 7:
            raise GrpcCodecError(f"Varint at offset {start} exceeds 10 bytes")
        b = buf[pos]
        pos += 1
        if shift == 63 and b > 1:
            raise GrpcCodecError(f"Varint at offset {start} exceeds 64 bits")
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val & 0xFFFFFFFFFFFFFFFF, pos
        shift += 7


def _to_signed(value, bits):
    """Interpret the low ``bits`` of a varint as a two's-complement integer."""
    value &= (1 << bits) - 1
    sign = 1 << (bits - 1)
    return value - (1 << bits) if value & sign else value


def _zigzag(value, bits):
    """Decode a ZigZag-encoded sint32/sint64 value."""
    value &= (1 << bits) - 1
    return (value >> 1) ^ -(value & 1)


def _decode_varint_scalar(typ, value):
    if typ == "int32":
        return _to_signed(value, 32)
    if typ == "int64":
        return _to_signed(value, 64)
    if typ == "uint32":
        return value & 0xFFFFFFFF
    if typ == "uint64":
        return value & 0xFFFFFFFFFFFFFFFF
    if typ == "sint32":
        return _zigzag(value, 32)
    if typ == "sint64":
        return _zigzag(value, 64)
    if typ == "bool":
        return bool(value)
    raise GrpcCodecError(f"Unsupported type {typ}")


def _decode_fixed_scalar(typ, raw):
    size = 8 if _WIRE_TYPE_FOR[typ] == _WT_FIXED64 else 4
    if len(raw) != size:
        raise GrpcCodecError(f"{typ} value must be {size} bytes, got {len(raw)}")
    if typ == "fixed64":
        return struct.unpack("<Q", raw)[0]
    if typ == "sfixed64":
        return struct.unpack("<q", raw)[0]
    if typ == "double":
        return struct.unpack("<d", raw)[0]
    if typ == "fixed32":
        return struct.unpack("<I", raw)[0]
    if typ == "sfixed32":
        return struct.unpack("<i", raw)[0]
    if typ == "float":
        return struct.unpack("<f", raw)[0]
    raise GrpcCodecError(f"Unsupported type {typ}")


def _read_packed(raw, typ, field_number):
    """Decode the contents of a packed repeated scalar field."""
    values = []
    if typ in _VARINT_TYPES:
        pos = 0
        while pos < len(raw):
            value, pos = _read_varint(raw, pos)
            values.append(_decode_varint_scalar(typ, value))
        return values
    size = 8 if _WIRE_TYPE_FOR[typ] == _WT_FIXED64 else 4
    if len(raw) % size:
        raise GrpcCodecError(
            f"Packed repeated field {field_number} has a truncated {typ} value"
        )
    for pos in range(0, len(raw), size):
        values.append(_decode_fixed_scalar(typ, raw[pos : pos + size]))
    return values


def _decode_scalar(typ, raw, sp, field_number):
    if typ in _VARINT_TYPES:
        return _decode_varint_scalar(typ, raw)
    if typ in ("fixed64", "sfixed64", "double", "fixed32", "sfixed32", "float"):
        return _decode_fixed_scalar(typ, raw)
    if typ == "string":
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GrpcCodecError(
                f"Field {field_number} is not valid UTF-8: {exc}"
            ) from exc
    if typ == "bytes":
        return base64.b64encode(raw).decode("ascii")
    if typ == "message":
        return decode_message(raw, sp.get("fields"))
    raise GrpcCodecError(f"Unsupported type {typ}")


def _merge_message(dst, src):
    """Merge a second occurrence of a singular embedded message (proto merge rules)."""
    for key, value in src.items():
        if key not in dst:
            dst[key] = value
            continue
        current = dst[key]
        if isinstance(current, dict) and isinstance(value, dict):
            _merge_message(current, value)
        elif isinstance(current, list) and isinstance(value, list):
            # Repeated sub-fields concatenate in wire order.
            current.extend(value)
        else:
            dst[key] = value


def _raw_value(raw):
    return base64.b64encode(raw).decode("ascii") if isinstance(raw, bytes) else raw


def _normalize_schema(schema):
    """Validate a schema mapping and key it by integer field number."""
    try:
        entries = {int(k): v for k, v in schema.items()}
    except (AttributeError, TypeError, ValueError) as exc:
        raise GrpcCodecError(f"Invalid schema: {exc}") from exc
    for number, spec in entries.items():
        if not isinstance(spec, dict):
            raise GrpcCodecError(f"Schema for field {number} must be an object")
        if "name" not in spec or "type" not in spec:
            raise GrpcCodecError(
                f"Schema for field {number} requires both 'name' and 'type'"
            )
        if spec["type"] not in _WIRE_TYPE_FOR:
            raise GrpcCodecError(
                f"Unsupported type {spec['type']!r} for field {number}"
            )
        fields = spec.get("fields")
        if fields is not None:
            if not isinstance(fields, dict):
                raise GrpcCodecError(
                    f"Schema 'fields' for field {number} must be an object"
                )
            _normalize_schema(fields)
    return entries


def decode_message(data, schema=None):
    """Decode a Protobuf v3 wire-format message.

    Without a schema, fields are reported by number (``{"1": ...}``).  With a
    schema, values are converted according to the supplied proto types.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise GrpcCodecError("Protobuf message payload must be bytes")
    data = bytes(data)
    norm = _normalize_schema(schema) if schema is not None else None

    out, pos, n = {}, 0, len(data)
    while pos < n:
        tag, pos = _read_varint(data, pos)
        fnum, wt = tag >> 3, tag & 7
        if fnum < 1 or fnum > _MAX_FIELD_NUMBER:
            raise GrpcCodecError(f"Field number {fnum} is out of range")
        if _RESERVED_FIELD_MIN <= fnum <= _RESERVED_FIELD_MAX:
            raise GrpcCodecError(f"Field number {fnum} is reserved")
        if wt in (3, 4):
            raise GrpcCodecError(
                f"Field {fnum} uses deprecated group wire type {wt}"
            )
        if wt not in (_WT_VARINT, _WT_FIXED64, _WT_LEN, _WT_FIXED32):
            raise GrpcCodecError(f"Field {fnum} uses unknown wire type {wt}")

        if wt == _WT_VARINT:
            raw, pos = _read_varint(data, pos)
        elif wt == _WT_FIXED64:
            if pos + 8 > n:
                raise GrpcCodecError(f"Truncated fixed64 field {fnum}")
            raw, pos = data[pos : pos + 8], pos + 8
        elif wt == _WT_LEN:
            ln, pos = _read_varint(data, pos)
            if ln > n - pos:
                raise GrpcCodecError(
                    f"Truncated length-delimited field {fnum}: "
                    f"need {ln} bytes, have {n - pos}"
                )
            raw, pos = data[pos : pos + ln], pos + ln
        else:
            if pos + 4 > n:
                raise GrpcCodecError(f"Truncated fixed32 field {fnum}")
            raw, pos = data[pos : pos + 4], pos + 4

        if norm is None:
            out[str(fnum)] = _raw_value(raw)
            continue

        sp = norm.get(fnum)
        if sp is None:
            continue
        name = sp["name"]
        typ = sp["type"]
        rep = bool(sp.get("repeated", False))
        if typ not in _WIRE_TYPE_FOR:
            raise GrpcCodecError(f"Unsupported type {typ}")
        is_packed = rep and typ in _PACKABLE_TYPES and wt == _WT_LEN
        if is_packed:
            out.setdefault(name, []).extend(_read_packed(raw, typ, fnum))
            continue
        if wt != _WIRE_TYPE_FOR[typ]:
            raise GrpcCodecError(
                f"Field {fnum} ({name}) expects wire type "
                f"{_WIRE_TYPE_FOR[typ]}, got {wt}"
            )
        value = _decode_scalar(typ, raw, sp, fnum)
        if rep:
            out.setdefault(name, []).append(value)
        elif typ == "message" and isinstance(out.get(name), dict):
            _merge_message(out[name], value)
        else:
            out[name] = value
    return out


def _decompress_gzip(payload, limit):
    """Inflate a gzip frame without ever buffering more than ``limit`` bytes.

    Concatenated gzip members are accepted; anything that is not a complete
    gzip stream within ``payload`` is rejected.
    """
    remaining = payload
    chunks = []
    total = 0
    while True:
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            # Cap the output so a decompression bomb cannot exhaust memory.
            chunk = decomp.decompress(remaining, limit - total + 1)
        except zlib.error as exc:
            raise GrpcCodecError(f"Invalid gzip frame: {exc}") from exc
        if len(chunk) > limit - total or decomp.unconsumed_tail:
            raise GrpcCodecError(
                f"Decompressed message exceeds max_message_bytes ({limit})"
            )
        total += len(chunk)
        chunks.append(chunk)
        if not decomp.eof:
            raise GrpcCodecError("Truncated gzip frame")
        remaining = decomp.unused_data
        if not remaining:
            return b"".join(chunks)
        if not remaining.startswith(b"\x1f\x8b"):
            raise GrpcCodecError("Unexpected trailing bytes after gzip stream")


def decode_frames(data, encoding="identity", schema=None,
                  max_message_bytes=DEFAULT_MAX_MESSAGE_BYTES):
    """Decode a stream of length-prefixed gRPC DATA frames."""
    if not isinstance(data, (bytes, bytearray)):
        raise GrpcCodecError("Frame data must be bytes")
    data = bytes(data)
    try:
        limit = int(max_message_bytes)
    except (TypeError, ValueError) as exc:
        raise GrpcCodecError("max_message_bytes must be an integer") from exc
    if limit < 0:
        raise GrpcCodecError("max_message_bytes must not be negative")
    enc = str(encoding or "identity").strip().lower()
    if enc not in ("identity", "gzip"):
        raise GrpcCodecError(f"Unsupported grpc-encoding {enc!r}")

    frames, pos, n = [], 0, len(data)
    while pos < n:
        if n - pos < 5:
            raise GrpcCodecError(
                f"Truncated frame header at offset {pos}: need 5 bytes, "
                f"have {n - pos}"
            )
        flag = data[pos]
        wlen = struct.unpack(">I", data[pos + 1 : pos + 5])[0]
        pos += 5
        if flag not in (0, 1):
            raise GrpcCodecError(f"Invalid compressed flag {flag} at offset {pos - 5}")
        if wlen > n - pos:
            raise GrpcCodecError(
                f"Truncated frame payload at offset {pos - 5}: "
                f"need {wlen} bytes, have {n - pos}"
            )
        payload = data[pos : pos + wlen]
        pos += wlen

        if flag:
            if enc != "gzip":
                raise GrpcCodecError(
                    f"Compressed frame requires grpc-encoding gzip, got {enc!r}"
                )
            raw = _decompress_gzip(payload, limit)
        else:
            if wlen > limit:
                raise GrpcCodecError(
                    f"Message exceeds max_message_bytes ({limit})"
                )
            raw = payload

        frames.append({
            "compressed": bool(flag),
            "wire_len": wlen,
            "decoded_len": len(raw),
            "fields": decode_message(raw, schema),
        })
    return frames


def _b64decode(text, what="Base64 value"):
    """Decode standard or URL-safe Base64 with optional padding."""
    if isinstance(text, bytes):
        try:
            text = text.decode("ascii")
        except UnicodeDecodeError as exc:
            raise GrpcCodecError(f"{what} is not ASCII: {exc}") from exc
    if not isinstance(text, str):
        raise GrpcCodecError(f"{what} must be a string")
    compact = "".join(text.split())
    compact = compact.replace("-", "+").replace("_", "/")
    pad = (-len(compact)) % 4
    if pad == 3:
        raise GrpcCodecError(f"{what} is invalid Base64")
    try:
        return base64.b64decode(compact + "=" * pad, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise GrpcCodecError(f"{what} is invalid Base64: {exc}") from exc


_ANY_SCHEMA = {
    "1": {"name": "type_url", "type": "string"},
    "2": {"name": "value", "type": "bytes"},
}

_STATUS_SCHEMA = {
    "1": {"name": "code", "type": "int32"},
    "2": {"name": "message", "type": "string"},
    # Decode each details entry as a google.protobuf.Any message.
    "3": {
        "name": "details",
        "type": "message",
        "repeated": True,
        "fields": _ANY_SCHEMA,
    },
}

_BAD_REQUEST_SCHEMA = {
    "1": {
        "name": "field_violations",
        "type": "message",
        "repeated": True,
        "fields": {
            "1": {"name": "field", "type": "string"},
            "2": {"name": "description", "type": "string"},
        },
    }
}

_RETRY_INFO_SCHEMA = {
    "1": {
        "name": "retry_delay",
        "type": "message",
        "fields": {
            "1": {"name": "seconds", "type": "int64"},
            "2": {"name": "nanos", "type": "int32"},
        },
    }
}

_ERROR_INFO_SCHEMA = {
    "1": {"name": "reason", "type": "string"},
    "2": {"name": "domain", "type": "string"},
    "3": {
        "name": "metadata",
        "type": "message",
        "repeated": True,
        "fields": {
            "1": {"name": "key", "type": "string"},
            "2": {"name": "value", "type": "string"},
        },
    },
}


def _decode_bad_request(raw):
    msg = decode_message(raw, _BAD_REQUEST_SCHEMA)
    return {"field_violations": msg.get("field_violations", [])}


def _decode_retry_info(raw):
    msg = decode_message(raw, _RETRY_INFO_SCHEMA)
    delay = msg.get("retry_delay")
    if delay is None:
        return {}
    # retry_delay is a google.protobuf.Duration; report both fields explicitly.
    return {
        "retry_delay": {
            "seconds": delay.get("seconds", 0),
            "nanos": delay.get("nanos", 0),
        }
    }


def _decode_error_info(raw):
    msg = decode_message(raw, _ERROR_INFO_SCHEMA)
    out = {}
    if "reason" in msg:
        out["reason"] = msg["reason"]
    if "domain" in msg:
        out["domain"] = msg["domain"]
    if "metadata" in msg:
        metadata = {}
        for entry in msg["metadata"]:
            metadata[entry.get("key", "")] = entry.get("value", "")
        out["metadata"] = metadata
    return out


_KNOWN_ANY_TYPES = {
    "google.rpc.BadRequest": _decode_bad_request,
    "google.rpc.RetryInfo": _decode_retry_info,
    "google.rpc.ErrorInfo": _decode_error_info,
}


def _decode_any(any_msg):
    """Dispatch a decoded ``google.protobuf.Any`` by type URL."""
    type_url = any_msg.get("type_url", "")
    if not type_url:
        raise GrpcCodecError("google.protobuf.Any is missing type_url")
    try:
        value = base64.b64decode(any_msg.get("value", ""), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise GrpcCodecError(f"google.protobuf.Any value is corrupt: {exc}") from exc
    type_name = type_url.rsplit("/", 1)[-1]
    handler = _KNOWN_ANY_TYPES.get(type_name)
    if handler is None:
        return {
            "@type": type_url,
            "raw_b64": base64.b64encode(value).decode("ascii"),
        }
    out = {"@type": type_url}
    out.update(handler(value))
    return out


def decode_status_details(b64_text, grpc_status=None):
    raw = _b64decode(b64_text, "grpc-status-details-bin")
    status = decode_message(raw, _STATUS_SCHEMA)
    code = status.get("code", 0)
    message = status.get("message", "")
    details = [_decode_any(item) for item in status.get("details", [])]

    if grpc_status is not None and str(grpc_status).strip() != "":
        try:
            status_code = int(str(grpc_status).strip())
        except ValueError as exc:
            raise GrpcCodecError(f"Invalid grpc-status {grpc_status!r}") from exc
        if status_code != 0 and status_code != code:
            raise GrpcCodecError(
                f"grpc-status {status_code} does not match "
                f"google.rpc.Status code {code}"
            )
    return {"code": code, "message": message, "details": details}


def inspect_case(case):
    name = "case"
    try:
        if not isinstance(case, dict):
            raise GrpcCodecError("Case must be a JSON object")
        name = str(case.get("name", "case"))
        hdrs = {str(k).lower(): v for k, v in (case.get("headers") or {}).items()}
        trls = {str(k).lower(): v for k, v in (case.get("trailers") or {}).items()}
        if case.get("body_b64") is not None:
            body = _b64decode(case["body_b64"], "body_b64")
        elif case.get("body_hex") is not None:
            try:
                body = bytes.fromhex(str(case["body_hex"]))
            except ValueError as exc:
                raise GrpcCodecError(f"body_hex is invalid hex: {exc}") from exc
        else:
            body = b""
        schema = case.get("schema")
        if schema is not None and not isinstance(schema, dict):
            raise GrpcCodecError("schema must be an object")
        frames = decode_frames(
            body,
            hdrs.get("grpc-encoding", "identity"),
            schema,
            case.get("max_message_bytes", DEFAULT_MAX_MESSAGE_BYTES),
        )
        status = None
        if "grpc-status-details-bin" in trls:
            status = decode_status_details(
                trls["grpc-status-details-bin"], trls.get("grpc-status")
            )
        return {"name": name, "valid": True, "error": None, "frame_count": len(frames), "frames": frames, "status": status}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "frame_count": 0, "frames": [], "status": None}
