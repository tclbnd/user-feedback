"""Baseline single-request FastCGI parser lacking multiplexing, 4-byte NV, padding, and state checks."""
import struct

ROLES = {1: "RESPONDER", 2: "AUTHORIZER", 3: "FILTER"}


def _perr(code):
    return {"op": "parse_stream", "ok": False, "error_code": code, "record_count": 0, "management": [], "requests": []}


def _decode_simple_nv(buf):
    out = {}
    off = 0
    while off + 2 <= len(buf):
        nlen = buf[off]
        vlen = buf[off + 1]
        off += 2
        name = buf[off:off + nlen].decode("utf-8", errors="replace")
        off += nlen
        val = buf[off:off + vlen].decode("utf-8", errors="replace")
        off += vlen
        out[name] = val
    return out


def parse_stream(hex_str):
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return _perr("INVALID_HEX")
    off = 0
    count = 0
    reqs = {}
    while off + 8 <= len(raw):
        ver, rtype, rid, clen, plen, _ = struct.unpack(">BBHHBB", raw[off:off + 8])
        off += 8
        body = raw[off:off + clen]
        off += clen
        count += 1
        if rtype == 1 and len(body) >= 3:
            role_id = struct.unpack(">H", body[:2])[0]
            reqs[rid] = {
                "request_id": rid, "role": ROLES.get(role_id), "keep_conn": bool(body[2] & 1),
                "params": {}, "params_closed": False, "stdin_hex": "", "stdin_closed": False,
                "stdout_hex": "", "stdout_closed": False, "aborted": False, "end_request": None,
            }
        elif rtype == 4 and rid in reqs:
            if clen == 0:
                reqs[rid]["params_closed"] = True
            else:
                reqs[rid]["params"].update(_decode_simple_nv(body))
        elif rtype == 5 and rid in reqs:
            if clen == 0:
                reqs[rid]["stdin_closed"] = True
            else:
                reqs[rid]["stdin_hex"] += body.hex()
    return {
        "op": "parse_stream", "ok": True, "error_code": None, "record_count": count,
        "management": [], "requests": [reqs[k] for k in sorted(reqs)],
    }


def encode_nv(pairs):
    buf = bytearray()
    for p in pairs:
        nb = p["name"].encode("utf-8")
        vb = p["value"].encode("utf-8")
        buf.append(len(nb) & 0x7F)
        buf.append(len(vb) & 0x7F)
        buf.extend(nb)
        buf.extend(vb)
    return {"op": "encode_nv", "ok": True, "error_code": None, "hex": bytes(buf).hex()}


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "parse_stream":
            out.append(parse_stream(item["hex"]))
        elif item["op"] == "encode_nv":
            out.append(encode_nv(item["pairs"]))
    return out
