"""Dual-stack LPM routing, minimal supernet aggregation, and CIDR exclusion."""
from .addr import (
    CidrMeshError,
    _CidrError,
    _LexError,
    _MAPPED_TOP96,
    _Network,
    _parse_address_text,
    _parse_network,
    format_address,
    parse_cidr,
)


# ---------------------------------------------------------------------------
# Case / operation schema validation
# ---------------------------------------------------------------------------

def _require_bool(value, field):
    if not isinstance(value, bool):
        raise CidrMeshError(field + " must be a boolean")
    return value


def _require_string_list(value, field):
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CidrMeshError(field + " must be a list of strings")
    return value


def _validate_lookup(routes, queries, ipv4_mapped_policy):
    if not isinstance(routes, list):
        raise CidrMeshError("routes must be a list")
    if not isinstance(queries, list):
        raise CidrMeshError("queries must be a list")
    if ipv4_mapped_policy not in ("separate", "map_to_ipv4"):
        raise CidrMeshError("invalid ipv4_mapped_policy")

    seen_ids = set()
    for index, route in enumerate(routes):
        if not isinstance(route, dict):
            raise CidrMeshError("each route must be an object")
        route_id = route.get("id")
        if not isinstance(route_id, str) or not route_id:
            raise CidrMeshError("route id must be a non-empty string")
        if route_id in seen_ids:
            raise CidrMeshError("duplicate route id: " + route_id)
        seen_ids.add(route_id)
        if not isinstance(route.get("cidr"), str):
            raise CidrMeshError("route cidr must be a string")
        if route.get("action") not in ("allow", "deny"):
            raise CidrMeshError("route action must be 'allow' or 'deny'")
        if "metric" in route:
            metric = route["metric"]
            if isinstance(metric, bool) or not isinstance(metric, int):
                raise CidrMeshError("route metric must be an int (not bool)")
        if "next_hop" in route and route["next_hop"] is not None:
            if not isinstance(route["next_hop"], str):
                raise CidrMeshError("route next_hop must be a string or null")
    for query in queries:
        if not isinstance(query, str):
            raise CidrMeshError("each query must be a string")


def _parse_networks(cidrs, strict_host_bits):
    """Parse every CIDR; return (_Network list, failing error code or None)."""
    networks = []
    for cidr in cidrs:
        try:
            networks.append(_parse_network(cidr, strict_host_bits))
        except _CidrError as err:
            return None, err.code
    return networks, None


# ---------------------------------------------------------------------------
# Dual-stack longest-prefix-match lookup
# ---------------------------------------------------------------------------

def _invalid_query(query):
    return dict(
        query=query, ok=False, effective_version=None, effective_address=None,
        matched=False, route_id=None, cidr=None, prefix_len=None,
        action=None, metric=None, next_hop=None, error_code="INVALID_ADDRESS",
    )


def _no_match(query, effective_version, effective_address):
    return dict(
        query=query, ok=True, effective_version=effective_version,
        effective_address=effective_address, matched=False, route_id=None,
        cidr=None, prefix_len=None, action="no_match", metric=None,
        next_hop=None, error_code=None,
    )


def lookup_routes(routes, queries, strict_host_bits=True, ipv4_mapped_policy="separate"):
    if not isinstance(routes, list) or not isinstance(queries, list):
        raise CidrMeshError("routes and queries must be lists")
    _validate_lookup(routes, queries, ipv4_mapped_policy)

    parsed_routes = []
    for insert_index, route in enumerate(routes):
        try:
            network = _parse_network(route["cidr"], strict_host_bits)
        except _CidrError as err:
            return dict(ok=False, ipv4_mapped_policy=ipv4_mapped_policy,
                        matches=[], error_code=err.code)
        parsed_routes.append((route, network, insert_index))

    matches = []
    for query in queries:
        try:
            version, value = _parse_address_text(query)
        except _LexError:
            matches.append(_invalid_query(query))
            continue

        effective_version = version
        effective_value = value
        if version == 6 and ipv4_mapped_policy == "map_to_ipv4" \
                and (value >> 32) == _MAPPED_TOP96:
            # IPv4-mapped IPv6 address: fall back to the IPv4 route table only.
            effective_version = 4
            effective_value = value & 0xFFFFFFFF

        effective_address = format_address(effective_version, effective_value)

        # Winner = minimum tuple (-prefix_len, metric, insert_index): longest
        # prefix, then lowest metric, then earliest insertion order.
        winner = None
        winner_key = None
        for route, network, insert_index in parsed_routes:
            if not network.contains_addr(effective_version, effective_value):
                continue
            key = (-network.prefix_len, route.get("metric", 0), insert_index)
            if winner_key is None or key < winner_key:
                winner = (route, network)
                winner_key = key

        if winner is None:
            matches.append(_no_match(query, effective_version, effective_address))
            continue

        route, network = winner
        matches.append(dict(
            query=query, ok=True, effective_version=effective_version,
            effective_address=effective_address, matched=True,
            route_id=route["id"], cidr=network.canonical,
            prefix_len=network.prefix_len, action=route["action"],
            metric=route.get("metric", 0), next_hop=route.get("next_hop"),
            error_code=None,
        ))

    return dict(ok=True, ipv4_mapped_policy=ipv4_mapped_policy,
                matches=matches, error_code=None)


# ---------------------------------------------------------------------------
# Minimal supernet aggregation
# ---------------------------------------------------------------------------

def _is_even_sibling(network):
    """True when this block is the even (low) half of a same-size sibling."""
    if network.prefix_len == 0:
        return False
    block_size = 1 << (network.width - network.prefix_len)
    return (network.value // block_size) % 2 == 0


def _aggregate(networks):
    """Merge duplicates, overlaps and recursively aligned sibling pairs."""
    if not networks:
        return []
    width = networks[0].width

    # Pass 1: drop covered blocks (duplicates, overlaps, contained prefixes).
    # Aligned CIDR blocks are either disjoint or nested, so after sorting by
    # address (shortest prefix first) a block is covered iff it nests inside
    # the last retained block still open at its starting address.
    unique = list({(n.version, n.value, n.prefix_len): n for n in networks}.values())
    unique.sort(key=lambda n: (n.value, n.prefix_len))
    # Interval stack of blocks whose ranges have not ended yet. Nested blocks
    # are pushed on top and always finish before their container, so after
    # popping every block ending before this address the new top (if any) is
    # exactly the block containing this address.
    open_blocks = []
    merged = []
    for network in unique:
        while open_blocks and open_blocks[-1].last_address < network.value:
            open_blocks.pop()
        if open_blocks:
            continue
        open_blocks.append(network)
        merged.append(network)
    merged.sort(key=lambda n: (n.value, n.prefix_len))

    # Pass 2: repeatedly merge adjacent aligned even/odd sibling pairs. The
    # list stays sorted and mutually disjoint after every round, so only
    # neighboring entries can possibly be siblings.
    while True:
        next_round = []
        index = 0
        changed = False
        while index < len(merged):
            current = merged[index]
            if index + 1 < len(merged):
                candidate = merged[index + 1]
                if (candidate.prefix_len == current.prefix_len
                        and candidate.value == current.value
                        + (1 << (width - current.prefix_len))
                        and _is_even_sibling(current)):
                    parent = _Network(
                        current.version, current.value,
                        current.prefix_len - 1, width,
                    )
                    next_round.append(parent)
                    index += 2
                    changed = True
                    continue
            next_round.append(current)
            index += 1
        merged = next_round
        if not changed:
            break

    return [network.canonical for network in merged]


def summarize_cidrs(cidrs, strict_host_bits=True):
    _require_string_list(cidrs, "cidrs")
    networks, error_code = _parse_networks(cidrs, strict_host_bits)
    if error_code is not None:
        return dict(ok=False, input_count=len(cidrs), output_count=0,
                    ipv4_cidrs=[], ipv6_cidrs=[], cidrs=[], error_code=error_code)

    v4 = _aggregate([n for n in networks if n.version == 4])
    v6 = _aggregate([n for n in networks if n.version == 6])
    combined = v4 + v6
    return dict(ok=True, input_count=len(cidrs), output_count=len(combined),
                ipv4_cidrs=v4, ipv6_cidrs=v6, cidrs=combined, error_code=None)


# ---------------------------------------------------------------------------
# CIDR exclusion (set difference) with minimal remaining-prefix cover
# ---------------------------------------------------------------------------

def _subtract(network, excluded):
    """Return the minimal canonical blocks covering network \\ excluded."""
    if excluded.version != network.version:
        return [network]
    # Aligned CIDR blocks are either disjoint or nested, never partially
    # overlapping in the unaligned sense.
    if network.last_address < excluded.value or excluded.last_address < network.value:
        return [network]
    if excluded.contains_net(network):
        return []
    pieces = []
    _split_around(network, excluded, pieces)
    return pieces


def _split_around(network, excluded, pieces):
    """Recursively peel aligned child blocks lying outside ``excluded``."""
    if excluded.contains_net(network):
        return
    if not network.contains_net(excluded):
        pieces.append(network)
        return
    child_size = 1 << (network.width - network.prefix_len - 1)
    low = _Network(network.version, network.value,
                   network.prefix_len + 1, network.width)
    high = _Network(network.version, network.value + child_size,
                    network.prefix_len + 1, network.width)
    for child in (low, high):
        if excluded.contains_net(child):
            continue
        if child.contains_net(excluded):
            _split_around(child, excluded, pieces)
        else:
            pieces.append(child)


def _difference(include_networks, exclude_networks):
    survivors = list(include_networks)
    for excluded in exclude_networks:
        next_survivors = []
        for network in survivors:
            next_survivors.extend(_subtract(network, excluded))
        survivors = next_survivors
        if not survivors:
            break
    return _aggregate(survivors)


def exclude_cidrs(include, exclude, strict_host_bits=True):
    _require_string_list(include, "include")
    _require_string_list(exclude, "exclude")

    include_networks, error_code = _parse_networks(include, strict_host_bits)
    if error_code is not None:
        return dict(ok=False, output_count=0, ipv4_cidrs=[], ipv6_cidrs=[],
                    cidrs=[], error_code=error_code)
    exclude_networks, error_code = _parse_networks(exclude, strict_host_bits)
    if error_code is not None:
        return dict(ok=False, output_count=0, ipv4_cidrs=[], ipv6_cidrs=[],
                    cidrs=[], error_code=error_code)

    v4 = _difference(
        [n for n in include_networks if n.version == 4],
        [n for n in exclude_networks if n.version == 4],
    )
    v6 = _difference(
        [n for n in include_networks if n.version == 6],
        [n for n in exclude_networks if n.version == 6],
    )
    combined = v4 + v6
    return dict(ok=True, output_count=len(combined), ipv4_cidrs=v4,
                ipv6_cidrs=v6, cidrs=combined, error_code=None)


# ---------------------------------------------------------------------------
# Case orchestration
# ---------------------------------------------------------------------------

def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CidrMeshError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise CidrMeshError("each operation must be an object")
            strict = _require_bool(op.get("strict_host_bits", True), "strict_host_bits")
            kind = op.get("op")
            if kind == "parse_cidr":
                out = parse_cidr(op.get("cidr"), strict_host_bits=strict)
            elif kind == "lookup":
                out = lookup_routes(
                    op.get("routes"), op.get("queries"),
                    strict_host_bits=strict,
                    ipv4_mapped_policy=op.get("ipv4_mapped_policy", "separate"),
                )
            elif kind == "summarize":
                cidrs = _require_string_list(op.get("cidrs", []), "cidrs")
                out = summarize_cidrs(cidrs, strict_host_bits=strict)
            elif kind == "exclude":
                include = _require_string_list(op.get("include", []), "include")
                exclude = _require_string_list(op.get("exclude", []), "exclude")
                out = exclude_cidrs(include, exclude, strict_host_bits=strict)
            else:
                raise CidrMeshError("unsupported op: " + repr(kind))
            results.append(dict(op=kind, **out))
        return dict(name=name, valid=True, error=None, results=results)
    except CidrMeshError as exc:
        return dict(name=name, valid=False, error=str(exc), results=[])
