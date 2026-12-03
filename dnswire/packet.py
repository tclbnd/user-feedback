"""Basic DNS packet parser and RRset sorter prototype."""
import struct
from .name import DnsWireError, decode_name

TYPE_NAMES = {1: "A", 2: "NS", 5: "CNAME", 6: "SOA", 12: "PTR", 15: "MX", 16: "TXT", 28: "AAAA", 33: "SRV", 41: "OPT"}


def _parse_rdata(rtype, rdata):
    if rtype == 1 and len(rdata) == 4:
        return {"address": ".".join(str(b) for b in rdata)}
    if rtype == 16 and len(rdata) >= 1:
        n = rdata[0]
        s = rdata[1 : 1 + n].decode("utf-8", errors="replace")
        return {"strings": [s], "text": s}
    return {"raw_hex": rdata.hex()}


def parse_packet(data, allow_forward_pointers=False):
    if len(data) < 12:
        return {"ok": False, "error_code": "truncated_header", "header": None, "questions": [], "answers": [], "authorities": [], "additionals": []}
    pid, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
    rcode = flags & 0xF
    header = {
        "id": pid, "qr": (flags >> 15) & 1, "opcode": (flags >> 11) & 0xF,
        "aa": (flags >> 10) & 1, "tc": (flags >> 9) & 1, "rd": (flags >> 8) & 1,
        "ra": (flags >> 7) & 1, "z": 0, "ad": 0, "cd": 0,
        "rcode": rcode, "extended_rcode": rcode,
        "qdcount": qd, "ancount": an, "nscount": ns, "arcount": ar,
    }
    pos = 12
    questions = []
    for _ in range(qd):
        qname, pos = decode_name(data, pos)
        qtype, qclass = struct.unpack("!HH", data[pos : pos + 4])
        pos += 4
        questions.append({"qname": qname, "qtype": qtype, "qtype_name": TYPE_NAMES.get(qtype, f"TYPE{qtype}"), "qclass": qclass})

    def _read_rrs(count):
        nonlocal pos
        out = []
        for _ in range(count):
            name, pos = decode_name(data, pos)
            rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", data[pos : pos + 10])
            pos += 10
            rdata = data[pos : pos + rdlen]
            pos += rdlen
            out.append({
                "name": name, "type": rtype, "type_name": TYPE_NAMES.get(rtype, f"TYPE{rtype}"),
                "class": rclass, "ttl": ttl, "rdlength": rdlen,
                "rdata": _parse_rdata(rtype, rdata), "rdata_hex": rdata.hex(),
            })
        return out

    answers, authorities, additionals = _read_rrs(an), _read_rrs(ns), _read_rrs(ar)
    return {"ok": True, "error_code": None, "header": header, "questions": questions, "answers": answers, "authorities": authorities, "additionals": additionals}


def canonicalize_rrset(data, section="answers", allow_forward_pointers=False):
    parsed = parse_packet(data, allow_forward_pointers=allow_forward_pointers)
    if not parsed["ok"]:
        return {"ok": False, "error_code": parsed["error_code"], "section": section, "rrsets": []}
    groups = {}
    for rr in parsed[section]:
        groups.setdefault((rr["name"], rr["class"], rr["type"]), []).append(rr)
    rrsets = [
        {
            "owner": owner, "class": rclass, "type": rtype, "type_name": TYPE_NAMES.get(rtype, f"TYPE{rtype}"),
            "min_ttl": min(r["ttl"] for r in rrs), "raw_count": len(rrs), "deduped_count": len(rrs),
            "records": [{"canonical_rdata_hex": h} for h in sorted(r["rdata_hex"] for r in rrs)],
        }
        for (owner, rclass, rtype), rrs in sorted(groups.items())
    ]
    return {"ok": True, "error_code": None, "section": section, "rrsets": rrsets}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise DnsWireError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            kind = op.get("op")
            raw = bytes.fromhex("".join(op.get("hex", "").split()))
            if kind == "parse_packet":
                results.append({"op": "parse_packet", **parse_packet(raw, allow_forward_pointers=op.get("allow_forward_pointers", False))})
            elif kind == "canonicalize_rrset":
                results.append({"op": "canonicalize_rrset", **canonicalize_rrset(raw, section=op.get("section", "answers"))})
            else:
                raise DnsWireError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except (DnsWireError, ValueError) as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
