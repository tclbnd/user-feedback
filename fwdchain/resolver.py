"""Basic proxy chain resolver and case evaluator."""
from .parsing import ForwardError, parse_forwarded, parse_peer, parse_xff, validate_host, validate_proto


class SchemaError(ValueError):
    """Error raised for malformed case input."""


def _get_hdr(headers, name):
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v if isinstance(v, list) else [v]
    return None


def resolve_chain(peer, headers, trusted_proxies, header_policy="prefer_forwarded", max_hops=16):
    peer_node = parse_peer(peer)
    fwd = _get_hdr(headers, "Forwarded")
    if fwd:
        chain = parse_forwarded(fwd)
        first = chain[0]
        node = first["for"]
        return {
            "source": "forwarded",
            "client_ip": node["ip"],
            "client_identifier": node["identifier"],
            "client_kind": node["kind"],
            "client_port": node["port"],
            "proto": first["proto"],
            "host": first["host"],
            "peer_ip": peer_node["ip"],
            "trusted_hops": 1,
            "stripped_proxies": [peer_node["ip"]],
            "chain": chain,
        }
    xff = _get_hdr(headers, "X-Forwarded-For")
    if xff:
        nodes = parse_xff(xff)
        first = nodes[0]
        xfp = _get_hdr(headers, "X-Forwarded-Proto")
        xfh = _get_hdr(headers, "X-Forwarded-Host")
        return {
            "source": "x-forwarded",
            "client_ip": first["ip"],
            "client_identifier": first["identifier"],
            "client_kind": first["kind"],
            "client_port": first["port"],
            "proto": validate_proto(xfp[0]) if xfp else None,
            "host": validate_host(xfh[0]) if xfh else None,
            "peer_ip": peer_node["ip"],
            "trusted_hops": 1,
            "stripped_proxies": [peer_node["ip"]],
            "chain": [{"for": n, "by": None, "proto": None, "host": None} for n in nodes],
        }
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


def evaluate_operation(item):
    op = item.get("op")
    if op != "resolve":
        raise SchemaError(f"unknown op: {op!r}")
    try:
        res = resolve_chain(
            item["peer"], item["headers"], item["trusted_proxies"],
            header_policy=item.get("header_policy", "prefer_forwarded"),
            max_hops=item.get("max_hops", 16),
        )
        return {"op": op, "ok": True, "error_code": None, "error": None, **res}
    except ForwardError as exc:
        return {
            "op": op, "ok": False, "error_code": exc.code, "error": str(exc),
            "source": None, "client_ip": None, "client_identifier": None, "client_kind": None,
            "client_port": None, "proto": None, "host": None, "peer_ip": None,
            "trusted_hops": 0, "stripped_proxies": [], "chain": [],
        }


def evaluate_case(case, default_name="case"):
    name = case.get("name", default_name) if isinstance(case, dict) else default_name
    try:
        return {"name": name, "valid": True, "error": None, "results": [evaluate_operation(o) for o in case["operations"]]}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
