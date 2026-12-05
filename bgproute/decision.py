"""BGP-4 best path selection (RFC 4271 §9.1) with route reflection (RFC 4456)."""
import ipaddress

ORIGINS = ("igp", "egp", "incomplete")
PEER_TYPES = ("ebgp", "ibgp")
ROLES = ("client", "non_client")


class BgpError(Exception):
    """Schema level problem with an input file."""


def _ip(text):
    return tuple(ipaddress.IPv4Address(text).packed)


def _check_ip(value, what):
    try:
        _ip(value)
    except (ipaddress.AddressValueError, TypeError, ValueError):
        raise BgpError(f"{what} must be an IPv4 address")
    return value


def _cluster_id(router):
    return router.get("cluster_id") or router["router_id"]


def _path_length(path):
    # RFC 4271 §9.1.2.2: an AS_SET counts as 1, regardless of its size.
    total = 0
    for seg in path:
        if seg["type"] == "seq":
            total += len(seg["asns"])
        elif seg["asns"]:
            total += 1
    return total


def _neighbor_as(route, router):
    path = route["as_path"]
    if path and path[0]["type"] == "seq" and path[0]["asns"]:
        return path[0]["asns"][0]
    return router["asn"]


def reject_reason(route, router, igp):
    if any(router["asn"] in seg["asns"] for seg in route["as_path"]):
        return "AS_LOOP"
    if route["originator_id"] == router["router_id"]:
        return "ORIGINATOR_LOOP"
    if _cluster_id(router) in route["cluster_list"]:
        return "CLUSTER_LOOP"
    if route["next_hop"] in router["local_addresses"]:
        return "NEXT_HOP_SELF"
    if route["next_hop"] not in igp:
        return "NEXT_HOP_UNREACHABLE"
    return None


def _med_filter(cands, router):
    # RFC 4271 §9.1.2.2 (c): MED is only compared between routes from the
    # same neighboring AS, unless always_compare_med is configured.
    if router["always_compare_med"]:
        low = min(r["med"] for r in cands)
        return [r for r in cands if r["med"] == low]
    return [r for r in cands if not any(
        _neighbor_as(c, router) == _neighbor_as(r, router) and c["med"] < r["med"]
        for c in cands)]


def _steps(router, igp):
    return [
        ("local_pref", lambda r: -r["local_pref"]),
        ("as_path", lambda r: _path_length(r["as_path"])),
        ("origin", lambda r: ORIGINS.index(r["origin"])),
        ("med", None),
        ("peer_type", lambda r: 0 if r["peer_type"] == "ebgp" else 1),
        ("igp_metric", lambda r: igp[r["next_hop"]]),
        # RFC 4456 §9: treat ORIGINATOR_ID as the BGP Identifier of the
        # advertising speaker when the route carries one.
        ("router_id", lambda r: _ip(r["originator_id"] or r["peer_router_id"])),
        ("cluster_list", lambda r: len(r["cluster_list"])),
        ("peer_address", lambda r: _ip(r["peer_ip"])),
    ]


def _pick(cands, router, igp):
    if len(cands) == 1:
        return cands[0], "only_route"
    for name, key in _steps(router, igp):
        if key is None:
            cands = _med_filter(cands, router)
        else:
            best = min(key(r) for r in cands)
            cands = [r for r in cands if key(r) == best]
        if len(cands) == 1:
            return cands[0], name
    return cands[0], "input_order"


def select_best(routes, router, igp):
    rejected = []
    usable = []
    for r in routes:
        reason = reject_reason(r, router, igp)
        if reason:
            rejected.append({"id": r["id"], "reason": reason})
        else:
            usable.append(r)
    ranking = []
    decided = None
    remaining = list(usable)
    while remaining:
        best, why = _pick(remaining, router, igp)
        if decided is None:
            decided = why
        ranking.append(best["id"])
        remaining = [r for r in remaining if r is not best]
    return {"best": ranking[0] if ranking else None, "decided_by": decided, "ranking": ranking, "rejected": rejected}


def advertise(route, to, router):
    if to["peer_ip"] == route["peer_ip"]:
        return {"advertise": False, "reason": "SPLIT_HORIZON"}
    path = [dict(seg, asns=list(seg["asns"])) for seg in route["as_path"]]
    if to["type"] == "ebgp":
        if path and path[0]["type"] == "seq":
            path[0]["asns"].insert(0, router["asn"])
        else:
            path.insert(0, {"type": "seq", "asns": [router["asn"]]})
        return {"advertise": True, "reason": None, "as_path": path, "originator_id": None, "cluster_list": []}
    if route["peer_type"] == "ebgp":
        return {"advertise": True, "reason": None, "as_path": path,
                "originator_id": route["originator_id"], "cluster_list": list(route["cluster_list"])}
    # RFC 4456 §8: a route learned from a non-client peer is reflected to
    # clients only; a route from a client goes to all other iBGP peers.
    if route["peer_role"] == "non_client" and to["type"] == "non_client":
        return {"advertise": False, "reason": "IBGP_NON_CLIENT"}
    return {"advertise": True, "reason": None, "as_path": path,
            "originator_id": route["originator_id"] or route["peer_router_id"],
            "cluster_list": [_cluster_id(router)] + list(route["cluster_list"])}


def _route(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
        raise BgpError("route needs a string id")
    r = {
        "id": raw["id"],
        "peer_ip": _check_ip(raw.get("peer_ip"), "peer_ip"),
        "peer_router_id": _check_ip(raw.get("peer_router_id"), "peer_router_id"),
        "peer_type": raw.get("peer_type"),
        "peer_role": raw.get("peer_role", "non_client"),
        "local_pref": raw.get("local_pref", 100),
        "as_path": raw.get("as_path", []),
        "origin": raw.get("origin", "igp"),
        "med": raw.get("med") if raw.get("med") is not None else 0,
        "next_hop": _check_ip(raw.get("next_hop"), "next_hop"),
        "originator_id": raw.get("originator_id"),
        "cluster_list": raw.get("cluster_list", []),
    }
    if r["peer_type"] not in PEER_TYPES or r["peer_role"] not in ROLES or r["origin"] not in ORIGINS:
        raise BgpError(f"route {r['id']}: bad peer_type, peer_role or origin")
    for key in ("local_pref", "med"):
        if not isinstance(r[key], int) or isinstance(r[key], bool) or r[key] < 0:
            raise BgpError(f"route {r['id']}: {key} must be a non-negative integer")
    if not isinstance(r["as_path"], list) or not all(
            isinstance(s, dict) and s.get("type") in ("seq", "set") and isinstance(s.get("asns"), list)
            and all(isinstance(a, int) and not isinstance(a, bool) for a in s["asns"]) for s in r["as_path"]):
        raise BgpError(f"route {r['id']}: as_path must be [{{type, asns}}]")
    if r["originator_id"] is not None:
        _check_ip(r["originator_id"], "originator_id")
    if not isinstance(r["cluster_list"], list):
        raise BgpError("cluster_list must be a list")
    for c in r["cluster_list"]:
        _check_ip(c, "cluster_list item")
    return r


def _router(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("asn"), int):
        raise BgpError("router needs an integer asn")
    router = {
        "asn": raw["asn"],
        "router_id": _check_ip(raw.get("router_id"), "router_id"),
        "cluster_id": raw.get("cluster_id"),
        "local_addresses": raw.get("local_addresses", []),
        "always_compare_med": bool(raw.get("always_compare_med", False)),
    }
    if router["cluster_id"] is not None:
        _check_ip(router["cluster_id"], "cluster_id")
    for a in router["local_addresses"]:
        _check_ip(a, "local address")
    return router


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise BgpError("top level must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise BgpError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise BgpError("operations must be a non-empty list")
    router = _router(payload.get("router"))
    igp = payload.get("igp", {})
    if not isinstance(igp, dict) or not all(isinstance(v, int) and v >= 0 for v in igp.values()):
        raise BgpError("igp must map next hop to a non-negative metric")
    for k in igp:
        _check_ip(k, "igp key")
    results = []
    for op in ops:
        kind = op.get("op") if isinstance(op, dict) else None
        if kind == "best":
            routes = [_route(r) for r in op.get("routes") or []]
            if len({r["id"] for r in routes}) != len(routes):
                raise BgpError("route ids must be unique")
            results.append({"op": kind, **select_best(routes, router, igp)})
        elif kind == "advertise":
            to = op.get("to")
            if not isinstance(to, dict) or to.get("type") not in ("ebgp",) + ROLES:
                raise BgpError("to.type must be ebgp, client or non_client")
            _check_ip(to.get("peer_ip"), "to.peer_ip")
            results.append({"op": kind, **advertise(_route(op.get("route")), to, router)})
        else:
            raise BgpError(f"unknown op: {kind!r}")
    return {"name": name, "valid": True, "error": None, "results": results}
