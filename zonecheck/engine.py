"""Minimal baseline implementation of DNS zone parser and auditor."""

import ipaddress


def _norm_name(raw, origin):
    if raw == "@":
        return origin.lower()
    if raw.endswith("."):
        return raw.lower()
    return f"{raw}.{origin}".lower()


def parse_zone(zone_text, origin, default_ttl=None):
    cur_origin = origin.lower() if origin.endswith(".") else origin.lower() + "."
    cur_ttl = default_ttl if default_ttl is not None else 3600
    records = []
    last_owner = cur_origin

    for lineno, raw_line in enumerate(zone_text.splitlines(), 1):
        line = raw_line.split(";", 1)[0].rstrip()
        if not line.strip():
            continue
        if line.lstrip().startswith("$ORIGIN"):
            parts = line.split()
            if len(parts) >= 2:
                cur_origin = _norm_name(parts[1], cur_origin)
            continue
        if line.lstrip().startswith("$TTL"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                cur_ttl = int(parts[1])
            continue

        indented = raw_line[0] in (" ", "\t")
        parts = line.split()
        idx = 0
        if indented:
            owner = last_owner
        else:
            owner = _norm_name(parts[0], cur_origin)
            last_owner = owner
            idx = 1

        ttl = cur_ttl
        rclass = "IN"
        if idx < len(parts) and parts[idx].isdigit():
            ttl = int(parts[idx])
            idx += 1
        if idx < len(parts) and parts[idx].upper() in ("IN", "CH", "HS"):
            rclass = parts[idx].upper()
            idx += 1
        if idx >= len(parts):
            return {"op": "parse", "ok": False, "error_code": "SYNTAX_ERROR", "origin": cur_origin, "records": []}

        rtype = parts[idx].upper()
        rest = parts[idx + 1 :]
        if rtype == "A":
            rdata = {"address": str(ipaddress.IPv4Address(rest[0]))}
        elif rtype == "AAAA":
            rdata = {"address": str(ipaddress.IPv6Address(rest[0]))}
        elif rtype in ("NS", "CNAME", "PTR"):
            rdata = {"target": _norm_name(rest[0], cur_origin)}
        elif rtype == "MX":
            rdata = {"preference": int(rest[0]), "exchange": _norm_name(rest[1], cur_origin)}
        elif rtype == "TXT":
            text = " ".join(rest).strip('"')
            rdata = {"strings": [text], "text": text}
        elif rtype == "SOA" and len(rest) >= 7:
            rdata = {
                "mname": _norm_name(rest[0], cur_origin),
                "rname": _norm_name(rest[1], cur_origin),
                "serial": int(rest[2]),
                "refresh": int(rest[3]),
                "retry": int(rest[4]),
                "expire": int(rest[5]),
                "minimum": int(rest[6]),
            }
        elif rtype == "SRV" and len(rest) >= 4:
            rdata = {
                "priority": int(rest[0]),
                "weight": int(rest[1]),
                "port": int(rest[2]),
                "target": _norm_name(rest[3], cur_origin),
            }
        else:
            rdata = {"raw": " ".join(rest)}

        records.append({
            "owner": owner,
            "ttl": ttl,
            "rclass": rclass,
            "rtype": rtype,
            "rdata": rdata,
            "line": lineno,
        })

    return {
        "op": "parse",
        "ok": True,
        "error_code": None,
        "origin": origin.lower() if origin.endswith(".") else origin.lower() + ".",
        "records": records,
    }


def audit_zone(zone_text, origin, default_ttl=None):
    parsed = parse_zone(zone_text, origin, default_ttl)
    if not parsed["ok"]:
        return {
            "op": "audit",
            "ok": False,
            "error_code": parsed["error_code"],
            "record_count": 0,
            "issue_count": 0,
            "issues": [],
        }

    apex = parsed["origin"]
    records = parsed["records"]
    issues = []

    soas = [r for r in records if r["rtype"] == "SOA"]
    if len(soas) != 1:
        issues.append({"code": "SOA_COUNT_ERROR", "owner": apex, "rtype": "SOA", "target": None})

    by_owner = {}
    for r in records:
        by_owner.setdefault(r["owner"], []).append(r)
        if not r["owner"].endswith(apex):
            issues.append({"code": "OUT_OF_ZONE_OWNER", "owner": r["owner"], "rtype": r["rtype"], "target": None})

    for owner, recs in by_owner.items():
        types = [r["rtype"] for r in recs]
        if "CNAME" in types and len(recs) > 1:
            issues.append({"code": "CNAME_COEXISTENCE", "owner": owner, "rtype": "CNAME", "target": None})

    issues.sort(key=lambda x: (x["code"], x["owner"], x["rtype"], x["target"] or ""))
    return {
        "op": "audit",
        "ok": len(issues) == 0,
        "error_code": None,
        "record_count": len(records),
        "issue_count": len(issues),
        "issues": issues,
    }


def run_operations(operations):
    out = []
    for item in operations:
        op = item.get("op")
        origin = item.get("origin", ".")
        default_ttl = item.get("default_ttl")
        zone_text = item.get("zone_text", "")
        if op == "parse":
            out.append(parse_zone(zone_text, origin, default_ttl))
        elif op == "audit":
            out.append(audit_zone(zone_text, origin, default_ttl))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
