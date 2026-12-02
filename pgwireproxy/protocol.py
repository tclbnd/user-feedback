"""PostgreSQL wire protocol frame decoder and session auditor."""
import base64
import struct


class ProtocolError(ValueError):
    """Raised when a wire frame cannot be decoded."""


def _read_cstr(buf: bytes, pos: int):
    end = buf.find(b"\x00", pos)
    if end < 0:
        return buf[pos:].decode("utf-8", errors="replace"), len(buf)
    return buf[pos:end].decode("utf-8", errors="replace"), end + 1


def inspect_session(spec: dict, fallback_name: str = "session") -> dict:
    name = spec.get("name") or fallback_name
    summary = {
        "protocol_version": None,
        "startup_params": {},
        "ssl_requested": False,
        "cancel_request": None,
        "auth_methods": [],
        "backend_pid": None,
        "tx_status": None,
        "query_count": 0,
        "error_codes": [],
    }
    try:
        if not isinstance(spec, dict) or not isinstance(spec.get("segments"), list) or not spec["segments"]:
            raise ProtocolError("session must contain non-empty segments list")
        messages = []
        started = False
        for seg in spec["segments"]:
            direction = seg.get("dir")
            raw = bytes.fromhex(seg["hex"]) if "hex" in seg else base64.b64decode(seg["b64"])
            off = 0
            while off < len(raw):
                if direction == "F" and not started:
                    if len(raw) - off < 8:
                        raise ProtocolError("truncated startup frame")
                    length, code = struct.unpack_from(">iI", raw, off)
                    body = raw[off + 8 : off + length]
                    off += length
                    parts = [p.decode("utf-8", errors="replace") for p in body.split(b"\x00") if p]
                    params = dict(zip(parts[0::2], parts[1::2]))
                    ver = f"{code >> 16}.{code & 0xFFFF}"
                    summary["protocol_version"] = ver
                    summary["startup_params"] = dict(params)
                    messages.append({"dir": "F", "type": "StartupMessage", "version": ver, "params": params})
                    started = True
                    continue
                if len(raw) - off < 5:
                    raise ProtocolError("truncated frame header")
                mtype = chr(raw[off])
                length = struct.unpack_from(">i", raw, off + 1)[0]
                payload = raw[off + 5 : off + 1 + length]
                off += 1 + length
                if direction == "F":
                    if mtype == "Q":
                        sql, _ = _read_cstr(payload, 0)
                        summary["query_count"] += 1
                        messages.append({"dir": "F", "type": "Query", "sql": sql})
                    elif mtype == "X":
                        messages.append({"dir": "F", "type": "Terminate"})
                    else:
                        raise ProtocolError(f"unsupported frontend message: {mtype}")
                else:
                    if mtype == "R":
                        code = struct.unpack_from(">i", payload, 0)[0]
                        if code == 0:
                            summary["auth_methods"].append("AuthenticationOk")
                            messages.append({"dir": "B", "type": "AuthenticationOk"})
                        else:
                            raise ProtocolError(f"unsupported auth code: {code}")
                    elif mtype == "S":
                        k, p = _read_cstr(payload, 0)
                        v, _ = _read_cstr(payload, p)
                        messages.append({"dir": "B", "type": "ParameterStatus", "name": k, "value": v})
                    elif mtype == "C":
                        tag, _ = _read_cstr(payload, 0)
                        messages.append({"dir": "B", "type": "CommandComplete", "tag": tag})
                    elif mtype == "Z":
                        st = chr(payload[0])
                        summary["tx_status"] = st
                        messages.append({"dir": "B", "type": "ReadyForQuery", "tx_status": st})
                    else:
                        raise ProtocolError(f"unsupported backend message: {mtype}")
        return {"name": name, "valid": True, "error": None, "summary": summary, "messages": messages}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "summary": summary, "messages": []}
