"""gRPC framing and Protobuf wire reader baseline."""
import base64
import gzip
import struct


class GrpcCodecError(ValueError):
    """Raised when frame or message decoding fails."""


def _read_varint(buf, pos):
    val, shift = 0, 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return val, pos


def decode_message(data, schema=None):
    out, pos, n = {}, 0, len(data)
    norm = {int(k): v for k, v in schema.items()} if schema is not None else None
    while pos < n:
        tag, pos = _read_varint(data, pos)
        fnum, wt = tag >> 3, tag & 7
        if wt == 0:
            raw, pos = _read_varint(data, pos)
        elif wt == 1:
            raw, pos = data[pos : pos + 8], pos + 8
        elif wt == 2:
            ln, pos = _read_varint(data, pos)
            raw, pos = data[pos : pos + ln], pos + ln
        elif wt == 5:
            raw, pos = data[pos : pos + 4], pos + 4
        else:
            continue
        if norm is None:
            out[str(fnum)] = base64.b64encode(raw).decode("ascii") if isinstance(raw, bytes) else raw
            continue
        sp = norm.get(fnum)
        if sp is None:
            continue
        name, typ, rep = sp["name"], sp["type"], bool(sp.get("repeated", False))
        if rep and wt == 2 and typ in ("int32", "int64", "uint32", "uint64", "sint32", "sint64"):
            vals, p = [], 0
            while p < len(raw):
                v, p = _read_varint(raw, p)
                vals.append(v)
            out[name] = vals
            continue
        if typ in ("int32", "int64", "uint32", "uint64", "sint32", "sint64"):
            val = raw
        elif typ == "bool":
            val = bool(raw)
        elif typ == "fixed64":
            val = struct.unpack("<Q", raw)[0]
        elif typ == "sfixed64":
            val = struct.unpack("<q", raw)[0]
        elif typ == "double":
            val = struct.unpack("<d", raw)[0]
        elif typ == "fixed32":
            val = struct.unpack("<I", raw)[0]
        elif typ == "sfixed32":
            val = struct.unpack("<i", raw)[0]
        elif typ == "float":
            val = struct.unpack("<f", raw)[0]
        elif typ == "string":
            val = raw.decode("utf-8")
        elif typ == "bytes":
            val = base64.b64encode(raw).decode("ascii")
        elif typ == "message":
            val = decode_message(raw, sp.get("fields"))
        else:
            raise GrpcCodecError(f"Unsupported type {typ}")
        if rep:
            out.setdefault(name, []).append(val)
        else:
            out[name] = val
    return out


def decode_frames(data, encoding="identity", schema=None, max_message_bytes=1048576):
    frames, pos, n = [], 0, len(data)
    while pos + 5 <= n:
        flag = data[pos]
        wlen = data[pos + 4]
        pos += 5
        payload = data[pos : pos + wlen]
        pos += wlen
        raw = gzip.decompress(payload) if flag else payload
        frames.append({
            "compressed": bool(flag),
            "wire_len": wlen,
            "decoded_len": len(raw),
            "fields": decode_message(raw, schema),
        })
    return frames


def decode_status_details(b64_text, grpc_status=None):
    raw = base64.b64decode(b64_text, validate=True)
    st = decode_message(raw, {
        "1": {"name": "code", "type": "int32"},
        "2": {"name": "message", "type": "string"},
        "3": {"name": "details", "type": "bytes", "repeated": True},
    })
    return {"code": st.get("code", 0), "message": st.get("message", ""), "details": st.get("details", [])}


def inspect_case(case):
    name = str(case.get("name", "case"))
    try:
        hdrs = {k.lower(): v for k, v in (case.get("headers") or {}).items()}
        trls = {k.lower(): v for k, v in (case.get("trailers") or {}).items()}
        if case.get("body_b64") is not None:
            body = base64.b64decode(case["body_b64"], validate=True)
        elif case.get("body_hex") is not None:
            body = bytes.fromhex(case["body_hex"])
        else:
            body = b""
        frames = decode_frames(body, hdrs.get("grpc-encoding", "identity"), case.get("schema"))
        status = None
        if "grpc-status-details-bin" in trls:
            status = decode_status_details(trls["grpc-status-details-bin"], trls.get("grpc-status"))
        return {"name": name, "valid": True, "error": None, "frame_count": len(frames), "frames": frames, "status": status}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "frame_count": 0, "frames": [], "status": None}
