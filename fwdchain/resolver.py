"""Proxy chain resolver and case evaluator.

Implements trusted-CIDR right-to-left hop stripping, Forwarded /
X-Forwarded-* precedence and conflict policies, hop limits and strict schema
validation for the JSON case format.
"""
import ipaddress

from .parsing import (
    ForwardError,
    parse_forwarded,
    parse_peer,
    parse_xff,
    validate_host,
    validate_proto,
)

POLICIES = ("prefer_forwarded", "strict_no_conflict", "forwarded_only")


class SchemaError(ValueError):
    """Error raised for malformed case input."""


def _get_hdr(headers, name):
    """Case-insensitive header lookup; normalize value to a list of strings."""
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            values = value if isinstance(value, list) else [value]
            return values
    return None


def _build_networks(cidrs):
    networks = []
    for entry in cidrs:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except (ValueError, TypeError) as exc:
            raise SchemaError("invalid trusted_proxies CIDR %r: %s" % (entry, exc))
    return networks


def _ip_trusted(node, networks):
    if node is None or node.get("ip") is None:
        return False
    try:
        addr = ipaddress.ip_address(node["ip"])
    except ValueError:
        return False
    return any(addr in net for net in networks)


def _failure(op, exc):
    return {
        "op": op, "ok": False, "error_code": exc.code, "error": str(exc),
        "source": None, "client_ip": None, "client_identifier": None,
        "client_kind": None, "client_port": None, "proto": None, "host": None,
        "peer_ip": None, "trusted_hops": 0, "stripped_proxies": [], "chain": [],
    }


def _peer_result(peer_node):
    return {
        "source": "peer",
        "client_ip": peer_node["ip"],
        "client_identifier": peer_node["identifier"],
        "client_kind": peer_node["kind"],
        "client_port": peer_node["port"],
        "proto": None,
        "host": None,
        "peer_ip": peer_node["ip"],
        "trusted_hops": 0,
        "stripped_proxies": [],
        "chain": [],
    }


def _client_fields(node):
    return {
        "client_ip": node["ip"],
        "client_identifier": node["identifier"],
        "client_kind": node["kind"],
        "client_port": node["port"],
    }


def _strip_hops(nodes_for, peer_ip, networks):
    """Right-to-left trusted-CIDR stripping.

    ``nodes_for`` are the ``for`` nodes of a forwarding chain ordered
    left (original client) to right (closest proxy).  Returns
    ``(k, stripped_proxies)`` where ``k`` is the retained source index and
    ``stripped_proxies`` begins with the direct peer IP.
    """
    stripped = [peer_ip]
    i = len(nodes_for) - 1
    while i > 0 and _ip_trusted(nodes_for[i], networks):
        stripped.append(nodes_for[i]["ip"])
        i -= 1
    return i, stripped


def _nearest_attr(chain, k, attr):
    """Effective proto/host: hop k, else nearest hop to its right that sets it."""
    for j in range(k, len(chain)):
        if chain[j][attr] is not None:
            return chain[j][attr]
    return None


def _resolve_forwarded(peer_node, fwd_values, networks, max_hops):
    chain = parse_forwarded(fwd_values)
    n = len(chain)
    if n == 0:
        raise ForwardError("MALFORMED_FORWARDED", "no Forwarded elements")
    if n > max_hops:
        raise ForwardError("TOO_MANY_HOPS", "forwarding chain has %d hops, limit %d" % (n, max_hops))
    for idx, elem in enumerate(chain):
        if elem["for"] is None:
            raise ForwardError("MISSING_FOR", "Forwarded element %d has no for parameter" % idx)

    k, stripped = _strip_hops([e["for"] for e in chain], peer_node["ip"], networks)
    node = chain[k]["for"]
    result = {
        "source": "forwarded",
        **_client_fields(node),
        "proto": _nearest_attr(chain, k, "proto"),
        "host": _nearest_attr(chain, k, "host"),
        "peer_ip": peer_node["ip"],
        "trusted_hops": len(stripped),
        "stripped_proxies": stripped,
        "chain": chain,
    }
    return result


def _split_csv(values):
    out = []
    for raw in values:
        if not isinstance(raw, str):
            raise ForwardError("MALFORMED_FORWARDED", "header value must be a string")
        for part in raw.split(","):
            token = part.strip()
            if token:
                out.append(token)
    return out


def _resolve_xff(peer_node, headers, networks, max_hops):
    nodes = parse_xff(_get_hdr(headers, "X-Forwarded-For"))
    n = len(nodes)
    if n == 0:
        raise ForwardError("INVALID_IP", "empty X-Forwarded-For header")
    if n > max_hops:
        raise ForwardError("TOO_MANY_HOPS", "forwarding chain has %d hops, limit %d" % (n, max_hops))

    k, stripped = _strip_hops(nodes, peer_node["ip"], networks)
    node = nodes[k]

    xfp_values = _get_hdr(headers, "X-Forwarded-Proto")
    xfh_values = _get_hdr(headers, "X-Forwarded-Host")
    proto_vals = _split_csv(xfp_values) if xfp_values else []
    host_vals = _split_csv(xfh_values) if xfh_values else []

    def pick(vals):
        m = len(vals)
        idx = m - (n - k)
        return vals[idx] if 0 <= idx < m else vals[0]

    proto = validate_proto(pick(proto_vals)) if proto_vals else None
    host = validate_host(pick(host_vals)) if host_vals else None

    chain = [{"for": x, "by": None, "proto": None, "host": None} for x in nodes]
    return {
        "source": "x-forwarded",
        **_client_fields(node),
        "proto": proto,
        "host": host,
        "peer_ip": peer_node["ip"],
        "trusted_hops": len(stripped),
        "stripped_proxies": stripped,
        "chain": chain,
    }


def _check_conflict(fwd_res, xff_res):
    """Reject disagreeing Forwarded vs X-Forwarded-* resolutions."""
    f_ip, x_ip = fwd_res["client_ip"], xff_res["client_ip"]
    if (f_ip is None) != (x_ip is None) or f_ip != x_ip:
        raise ForwardError(
            "HEADER_CONFLICT",
            "Forwarded client %r conflicts with X-Forwarded-For client %r" % (f_ip, x_ip),
        )
    if fwd_res["proto"] is not None and xff_res["proto"] is not None:
        if fwd_res["proto"] != xff_res["proto"]:
            raise ForwardError(
                "HEADER_CONFLICT",
                "proto conflict: Forwarded=%r X-Forwarded-Proto=%r"
                % (fwd_res["proto"], xff_res["proto"]),
            )
    if fwd_res["host"] is not None and xff_res["host"] is not None:
        if fwd_res["host"] != xff_res["host"]:
            raise ForwardError(
                "HEADER_CONFLICT",
                "host conflict: Forwarded=%r X-Forwarded-Host=%r"
                % (fwd_res["host"], xff_res["host"]),
            )


def resolve_chain(peer, headers, trusted_proxies,
                  header_policy="prefer_forwarded", max_hops=16):
    """Resolve the originating client from proxy forwarding headers."""
    if header_policy not in POLICIES:
        raise SchemaError("invalid header_policy: %r" % (header_policy,))
    if isinstance(max_hops, bool) or not isinstance(max_hops, int) or max_hops < 1:
        raise SchemaError("max_hops must be an integer >= 1")
    if not isinstance(headers, dict):
        raise SchemaError("headers must be an object")
    networks = _build_networks(trusted_proxies)

    peer_node = parse_peer(peer)

    fwd_values = _get_hdr(headers, "Forwarded")
    xff_values = _get_hdr(headers, "X-Forwarded-For")
    has_fwd = bool(fwd_values)
    has_xff = bool(xff_values)

    # Anti-spoofing: a direct, untrusted peer may not inject forwarding data.
    if not _ip_trusted(peer_node, networks):
        return _peer_result(peer_node)

    if header_policy == "forwarded_only":
        if has_fwd:
            return _resolve_forwarded(peer_node, fwd_values, networks, max_hops)
        return _peer_result(peer_node)

    if header_policy == "strict_no_conflict" and has_fwd and has_xff:
        fwd_res = _resolve_forwarded(peer_node, fwd_values, networks, max_hops)
        xff_res = _resolve_xff(peer_node, headers, networks, max_hops)
        _check_conflict(fwd_res, xff_res)
        return fwd_res

    if has_fwd:  # prefer_forwarded (or strict mode without both present)
        return _resolve_forwarded(peer_node, fwd_values, networks, max_hops)
    if has_xff:
        return _resolve_xff(peer_node, headers, networks, max_hops)
    return _peer_result(peer_node)


def _validate_operation(item):
    if not isinstance(item, dict):
        raise SchemaError("operation must be an object")
    op = item.get("op")
    if op != "resolve":
        raise SchemaError("unknown op: %r" % (op,))
    peer = item.get("peer")
    if not isinstance(peer, str) or not peer:
        raise SchemaError("peer must be a non-empty string")
    headers = item.get("headers")
    if not isinstance(headers, dict):
        raise SchemaError("headers must be an object")
    lowered = set()
    for key, value in headers.items():
        if not isinstance(key, str):
            raise SchemaError("header names must be strings")
        low = key.lower()
        if low in lowered:
            raise SchemaError("duplicate header keys differing only by case: %r" % key)
        lowered.add(low)
        values = value if isinstance(value, list) else [value]
        if not values or not all(isinstance(v, str) for v in values):
            raise SchemaError("header %r values must be non-empty strings" % key)
    trusted = item.get("trusted_proxies")
    if not isinstance(trusted, list) or not all(isinstance(c, str) for c in trusted):
        raise SchemaError("trusted_proxies must be a list of CIDR strings")
    # Eagerly validate CIDR syntax for schema errors.
    _build_networks(trusted)
    policy = item.get("header_policy", "prefer_forwarded")
    if policy not in POLICIES:
        raise SchemaError("invalid header_policy: %r" % (policy,))
    max_hops = item.get("max_hops", 16)
    if isinstance(max_hops, bool) or not isinstance(max_hops, int) or max_hops < 1:
        raise SchemaError("max_hops must be an integer >= 1")


def evaluate_operation(item):
    _validate_operation(item)
    op = item["op"]
    try:
        res = resolve_chain(
            item["peer"], item["headers"], item["trusted_proxies"],
            header_policy=item.get("header_policy", "prefer_forwarded"),
            max_hops=item.get("max_hops", 16),
        )
        return {"op": op, "ok": True, "error_code": None, "error": None, **res}
    except ForwardError as exc:
        return _failure(op, exc)


def evaluate_case(case, default_name="case"):
    name = case.get("name", default_name) if isinstance(case, dict) else default_name
    if not isinstance(case, dict):
        return {"name": name, "valid": False, "error": "case must be an object", "results": []}
    operations = case.get("operations")
    if not isinstance(operations, list) or not operations:
        return {
            "name": name,
            "valid": False,
            "error": "operations must be a non-empty list",
            "results": [],
        }
    try:
        results = [evaluate_operation(op) for op in operations]
    except SchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
