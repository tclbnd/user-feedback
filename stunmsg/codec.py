"""Baseline minimal STUN decoder supporting only simple Binding requests."""
import ipaddress
import struct

MAGIC_COOKIE = 0x2112A442


def _derr(code):
    return {
        "op": "decode", "ok": False, "error_code": code, "method": None,
        "msg_class": None, "transaction_id": None, "attributes": [],
        "integrity_valid": None, "fingerprint_valid": None,
        "unknown_comprehension_required": [],
    }


def decode_message(hex_str, key=None):
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return _derr("INVALID_HEX")
    if len(raw) < 20:
        return _derr("TRUNCATED")
    mtype, mlen, cookie = struct.unpack(">HHI", raw[:8])
    if cookie != MAGIC_COOKIE:
        return _derr("INVALID_COOKIE")
    txid = raw[8:20].hex()
    attrs = []
    off = 20
    while off + 4 <= min(len(raw), 20 + mlen):
        atype, alen = struct.unpack(">HH", raw[off:off + 4])
        off += 4
        val = raw[off:off + alen]
        off += alen
        if atype == 0x0001 and len(val) == 8:
            port = struct.unpack(">H", val[2:4])[0]
            ip = str(ipaddress.IPv4Address(val[4:8]))
            attrs.append({"type": "MAPPED-ADDRESS", "family": "ipv4", "ip": ip, "port": port})
        elif atype == 0x0006:
            attrs.append({"type": "USERNAME", "value": val.decode("utf-8", errors="replace")})
    return {
        "op": "decode", "ok": True, "error_code": None,
        "method": mtype & 0x0FFF, "msg_class": "request",
        "transaction_id": txid, "attributes": attrs,
        "integrity_valid": None, "fingerprint_valid": None,
        "unknown_comprehension_required": [],
    }


def encode_message(method, msg_class, transaction_id, attributes, key=None, add_fingerprint=False):
    return {"op": "encode", "ok": False, "error_code": "INVALID_ATTRIBUTE", "hex": None}


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "decode":
            out.append(decode_message(item["hex"], key=item.get("key")))
        elif item["op"] == "encode":
            out.append(encode_message(
                item["method"], item["msg_class"], item["transaction_id"],
                item["attributes"], key=item.get("key"),
                add_fingerprint=item.get("add_fingerprint", False),
            ))
    return out
