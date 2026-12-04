"""Baseline MQTT packet decoder and topic matcher."""

PACKET_NAMES = {
    1: "CONNECT", 2: "CONNACK", 3: "PUBLISH", 4: "PUBACK", 5: "PUBREC",
    6: "PUBREL", 7: "PUBCOMP", 8: "SUBSCRIBE", 9: "SUBACK", 10: "UNSUBSCRIBE",
    11: "UNSUBACK", 12: "PINGREQ", 13: "PINGRESP", 14: "DISCONNECT",
}


def _err(code):
    return {
        "op": "decode_packet", "ok": False, "error_code": code,
        "packet_type": None, "flags": None, "dup": None, "qos": None,
        "retain": None, "packet_id": None, "topic": None, "payload_len": None,
        "subscriptions": [],
    }


def _decode_vbi(data, pos):
    mult = 1
    val = 0
    for _ in range(4):
        if pos >= len(data):
            return None, pos
        b = data[pos]
        pos += 1
        val += (b & 0x7F) * mult
        if (b & 0x80) == 0:
            return val, pos
        mult *= 128
    return None, pos


def decode_packet(hex_str, protocol_version=4):
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return _err("INVALID_HEX")
    if len(raw) < 2:
        return _err("TRUNCATED")
    ptype = raw[0] >> 4
    flags = raw[0] & 0x0F
    if ptype not in PACKET_NAMES:
        return _err("INVALID_PACKET_TYPE")
    rem_len, pos = _decode_vbi(raw, 1)
    if rem_len is None or pos + rem_len > len(raw):
        return _err("TRUNCATED")
    body = raw[pos:pos + rem_len]
    out = {
        "op": "decode_packet", "ok": True, "error_code": None,
        "packet_type": PACKET_NAMES[ptype], "flags": flags,
        "dup": None, "qos": None, "retain": None, "packet_id": None,
        "topic": None, "payload_len": None, "subscriptions": [],
    }
    if ptype == 3:
        qos = (flags >> 1) & 0x03
        out["dup"] = bool((flags >> 3) & 1)
        out["qos"] = qos
        out["retain"] = bool(flags & 1)
        if len(body) < 2:
            return _err("TRUNCATED")
        tlen = int.from_bytes(body[:2], "big")
        if 2 + tlen > len(body):
            return _err("TRUNCATED")
        out["topic"] = body[2:2 + tlen].decode("utf-8", errors="replace")
        off = 2 + tlen
        if qos > 0:
            if off + 2 > len(body):
                return _err("TRUNCATED")
            out["packet_id"] = int.from_bytes(body[off:off + 2], "big")
            off += 2
        out["payload_len"] = len(body) - off
    elif ptype == 8:
        if len(body) < 2:
            return _err("TRUNCATED")
        out["packet_id"] = int.from_bytes(body[:2], "big")
        off = 2
        subs = []
        while off < len(body):
            if off + 2 > len(body):
                return _err("TRUNCATED")
            flen = int.from_bytes(body[off:off + 2], "big")
            off += 2
            if off + flen + 1 > len(body):
                return _err("TRUNCATED")
            flt = body[off:off + flen].decode("utf-8", errors="replace")
            off += flen
            qos = body[off] & 0x03
            off += 1
            subs.append({"filter": flt, "qos": qos})
        out["subscriptions"] = subs
    return out


def validate_filter(flt):
    if not flt:
        return {"op": "validate_filter", "valid": False, "error_code": "INVALID_FILTER"}
    if "#" in flt and not flt.endswith("#"):
        return {"op": "validate_filter", "valid": False, "error_code": "INVALID_FILTER"}
    return {"op": "validate_filter", "valid": True, "error_code": None}


def match_topic(topic, filters):
    if not topic:
        return {"op": "match_topic", "ok": False, "error_code": "INVALID_TOPIC", "matched": []}
    tparts = topic.split("/")
    matched = []
    for f in filters:
        fparts = f.split("/")
        ok = True
        for i, fp in enumerate(fparts):
            if fp == "#":
                break
            if i >= len(tparts):
                ok = False
                break
            if fp != "+" and fp != tparts[i]:
                ok = False
                break
        else:
            if len(fparts) != len(tparts):
                ok = False
        if ok:
            matched.append(f)
    return {"op": "match_topic", "ok": True, "error_code": None, "matched": matched}


def run_scenario(operations):
    out = []
    for item in operations:
        op = item["op"]
        if op == "decode_packet":
            out.append(decode_packet(item["hex"], item.get("protocol_version", 4)))
        elif op == "validate_filter":
            out.append(validate_filter(item["filter"]))
        elif op == "match_topic":
            out.append(match_topic(item["topic"], item["filters"]))
    return out
