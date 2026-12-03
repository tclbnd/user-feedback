"""Basic route lookup, summarization, and exclusion prototype."""
import ipaddress
from .addr import CidrMeshError, parse_cidr


def lookup_routes(routes, queries, strict_host_bits=True, ipv4_mapped_policy="separate"):
    if not isinstance(routes, list) or not isinstance(queries, list):
        raise CidrMeshError("routes and queries must be lists")
    parsed_routes = [(r, ipaddress.ip_network(r["cidr"], strict=False)) for r in routes]
    matches = []
    for q in queries:
        try:
            addr = ipaddress.ip_address(q.strip())
        except ValueError:
            matches.append({"query": q, "ok": False, "effective_version": None, "effective_address": None,
                            "matched": False, "route_id": None, "cidr": None, "prefix_len": None,
                            "action": None, "metric": None, "next_hop": None, "error_code": "INVALID_ADDRESS"})
            continue
        chosen = None
        for r, net in parsed_routes:
            if net.version == addr.version and addr in net:
                chosen = (r, net)
        if chosen is None:
            matches.append({"query": q, "ok": True, "effective_version": addr.version, "effective_address": str(addr),
                            "matched": False, "route_id": None, "cidr": None, "prefix_len": None,
                            "action": "no_match", "metric": None, "next_hop": None, "error_code": None})
        else:
            r, net = chosen
            matches.append({"query": q, "ok": True, "effective_version": addr.version, "effective_address": str(addr),
                            "matched": True, "route_id": r["id"], "cidr": str(net), "prefix_len": net.prefixlen,
                            "action": r["action"], "metric": r.get("metric", 0), "next_hop": r.get("next_hop"), "error_code": None})
    return {"ok": True, "ipv4_mapped_policy": ipv4_mapped_policy, "matches": matches, "error_code": None}


def summarize_cidrs(cidrs, strict_host_bits=True):
    v4 = sorted({str(ipaddress.ip_network(c, strict=False)) for c in cidrs if ipaddress.ip_network(c, strict=False).version == 4})
    v6 = sorted({str(ipaddress.ip_network(c, strict=False)) for c in cidrs if ipaddress.ip_network(c, strict=False).version == 6})
    return {"ok": True, "input_count": len(cidrs), "output_count": len(v4) + len(v6),
            "ipv4_cidrs": v4, "ipv6_cidrs": v6, "cidrs": v4 + v6, "error_code": None}


def exclude_cidrs(include, exclude, strict_host_bits=True):
    exc = {str(ipaddress.ip_network(c, strict=False)) for c in exclude}
    kept = [ipaddress.ip_network(c, strict=False) for c in include if str(ipaddress.ip_network(c, strict=False)) not in exc]
    v4 = sorted({str(n) for n in kept if n.version == 4})
    v6 = sorted({str(n) for n in kept if n.version == 6})
    return {"ok": True, "output_count": len(v4) + len(v6), "ipv4_cidrs": v4, "ipv6_cidrs": v6, "cidrs": v4 + v6, "error_code": None}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CidrMeshError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse_cidr":
                out = parse_cidr(op.get("cidr"), strict_host_bits=op.get("strict_host_bits", True))
            elif k == "lookup":
                out = lookup_routes(op.get("routes"), op.get("queries"),
                                    strict_host_bits=op.get("strict_host_bits", True),
                                    ipv4_mapped_policy=op.get("ipv4_mapped_policy", "separate"))
            elif k == "summarize":
                out = summarize_cidrs(op.get("cidrs", []), strict_host_bits=op.get("strict_host_bits", True))
            elif k == "exclude":
                out = exclude_cidrs(op.get("include", []), op.get("exclude", []), strict_host_bits=op.get("strict_host_bits", True))
            else:
                raise CidrMeshError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CidrMeshError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
