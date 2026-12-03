"""Multi-package transitive dependency solver.

Implements the deterministic single-version resolution described in
README.md:

* strategies ``minimal`` (lowest feasible version first) and ``highest``
  (highest feasible version first);
* lexicographic package selection with full backtracking;
* directed dependency-cycle detection with rotated cycle reporting;
* precise conflict reporting with the accumulated requirement chain,
  captured from the deepest failed search state.
"""

from .version import (
    SemverError,
    compare_versions,
    parse_range,
    parse_version,
    satisfies,
    select_versions,
)

# Source label used for constraints that come from the ``root`` mapping.
ROOT_SOURCE = "root"


def _ordered_candidates(pkg, requirements, registry, strategy):
    """Return registry version keys for ``pkg`` satisfying every requirement.

    Ordering follows ``strategy``; precedence ties keep registry insertion
    order.
    """
    versions = registry.get(pkg, {})
    eligible = []
    for index, raw_version in enumerate(versions.keys()):
        parsed = parse_version(raw_version)  # already validated upstream
        ok = True
        for req in requirements.get(pkg, []):
            if not satisfies(parsed, req["range"]):
                ok = False
                break
        if ok:
            eligible.append((index, raw_version, parsed))

    if strategy == "minimal":
        eligible.sort(
            key=lambda item: _prec_key(item[2])
        )  # stable: ties keep index order
    else:
        eligible.sort(key=_DescKey)
    return [raw for _idx, raw, _parsed in eligible]


def _prec_key(v):
    from .version import precedence_key

    return precedence_key(v)


class _DescKey:
    """Sort key wrapper giving descending precedence with stable ties."""

    __slots__ = ("item",)

    def __init__(self, item):
        self.item = item

    def __lt__(self, other):
        idx_a, _raw_a, va = self.item
        idx_b, _raw_b, vb = other.item
        c = compare_versions(va, vb)
        if c != 0:
            return c > 0  # higher precedence sorts first
        return idx_a < idx_b  # insertion order on ties


def _sorted_requirements(req_list):
    return [
        {"from": req["from"], "range": req["range"]}
        for req in sorted(req_list, key=lambda r: (r["from"], r["range"]))
    ]


def resolve_dependencies(root, registry, strategy="minimal"):
    """Resolve a single version for every reachable package.

    Returns one of::

        {"status": "ok",       "resolved": {...}, "cycle": None, "conflict": None}
        {"status": "cycle",    "resolved": None,  "cycle": [...], "conflict": None}
        {"status": "conflict", "resolved": None,  "cycle": None,  "conflict": {...}}

    Raises :class:`SemverError` for malformed schemas, versions or ranges.
    """
    if strategy not in ("minimal", "highest"):
        raise SemverError(f"unknown strategy: {strategy!r}")
    if root is None:
        root = {}
    if not isinstance(root, dict):
        raise SemverError("resolve 'root' must be an object mapping package to range")
    if registry is None:
        registry = {}
    if not isinstance(registry, dict):
        raise SemverError(
            "resolve 'registry' must be an object mapping package to versions"
        )

    # ---- Validate and normalize the registry -----------------------------
    reg = {}
    for pkg, versions in registry.items():
        if not isinstance(pkg, str) or not pkg:
            raise SemverError("registry package names must be non-empty strings")
        if not isinstance(versions, dict):
            raise SemverError(f"registry[{pkg!r}] must be an object")
        version_map = {}
        for raw_version, deps in versions.items():
            if not isinstance(raw_version, str) or not raw_version:
                raise SemverError(
                    f"registry[{pkg!r}] version keys must be non-empty strings"
                )
            parse_version(raw_version)  # strict SemVer validation
            if not isinstance(deps, dict):
                raise SemverError(
                    f"registry[{pkg!r}][{raw_version!r}] dependencies must be an object"
                )
            dep_map = {}
            for dep_name, dep_range in deps.items():
                if not isinstance(dep_name, str) or not dep_name:
                    raise SemverError(
                        f"dependency names under {pkg}@{raw_version} must be "
                        "non-empty strings"
                    )
                if not isinstance(dep_range, str) or not dep_range:
                    raise SemverError(
                        f"dependency range {pkg}@{raw_version} -> {dep_name} "
                        "must be a non-empty string"
                    )
                parse_range(dep_range)  # range syntax validation
                dep_map[dep_name] = dep_range
            version_map[raw_version] = dep_map
        reg[pkg] = version_map

    # ---- Root constraints -------------------------------------------------
    requirements = {}
    for pkg, expr in root.items():
        if not isinstance(pkg, str) or not pkg:
            raise SemverError("root package names must be non-empty strings")
        if not isinstance(expr, str) or not expr:
            raise SemverError(f"root range for {pkg!r} must be a non-empty string")
        parse_range(expr)
        requirements.setdefault(pkg, []).append(
            {"from": ROOT_SOURCE, "range": expr}
        )

    # Terminal-prune traces collected across the whole search.
    traces = {"conflicts": [], "cycles": [], "sequence": 0}

    def record_conflict(depth, package, req_list):
        traces["sequence"] += 1
        traces["conflicts"].append(
            {
                "depth": depth,
                "seq": traces["sequence"],
                "conflict": {
                    "package": package,
                    "requirements": _sorted_requirements(req_list),
                },
            }
        )

    def record_cycle(cycle_path):
        traces["sequence"] += 1
        traces["cycles"].append({"seq": traces["sequence"], "cycle": cycle_path})

    def find_cycle(chosen):
        """Return a deterministic cycle path rotated to its lex-min node.

        The path repeats its first node at the end, e.g. ``["a", "b", "a"]``.
        Only edges induced by chosen versions between chosen packages count.
        """
        nodes = sorted(chosen.keys())
        adjacency = {}
        for pkg in nodes:
            deps = reg.get(pkg, {}).get(chosen[pkg], {})
            adjacency[pkg] = sorted(dep for dep in deps if dep in chosen)

        color = {node: 0 for node in nodes}  # 0=unvisited, 1=stack, 2=done
        stack = []

        def dfs(node):
            color[node] = 1
            stack.append(node)
            for nxt in adjacency[node]:
                if color[nxt] == 0:
                    found = dfs(nxt)
                    if found is not None:
                        return found
                elif color[nxt] == 1:
                    start = stack.index(nxt)
                    cycle_nodes = stack[start:]
                    pivot = min(range(len(cycle_nodes)), key=lambda i: cycle_nodes[i])
                    rotated = cycle_nodes[pivot:] + cycle_nodes[:pivot]
                    return rotated + [rotated[0]]
            stack.pop()
            color[node] = 2
            return None

        for node in nodes:
            if color[node] == 0:
                found = dfs(node)
                if found is not None:
                    return found
        return None

    def find_violation(chosen, reqs):
        """Return the lexicographically smallest chosen package whose chosen
        version fails one of its active requirements, or ``None``."""
        for pkg in sorted(chosen.keys()):
            for req in reqs.get(pkg, []):
                if not satisfies(chosen[pkg], req["range"]):
                    return pkg
        return None

    def search(chosen, reqs):
        # 1. Cycles induced by the current assignment prune immediately.
        cycle_path = find_cycle(chosen)
        if cycle_path is not None:
            record_cycle(cycle_path)
            return None

        # 2. Constraints on already-chosen packages must keep holding.
        bad_pkg = find_violation(chosen, reqs)
        if bad_pkg is not None:
            record_conflict(len(chosen), bad_pkg, reqs[bad_pkg])
            return None

        # 3. Pick the lexicographically smallest active unchosen package.
        active = [pkg for pkg in reqs if pkg not in chosen and reqs[pkg]]
        if not active:
            return dict(chosen)  # complete acyclic assignment

        pkg = min(active)
        pkg_reqs = reqs.get(pkg, [])

        if pkg not in reg:
            record_conflict(len(chosen), pkg, pkg_reqs)
            return None

        candidates = _ordered_candidates(pkg, reqs, reg, strategy)
        if not candidates:
            record_conflict(len(chosen), pkg, pkg_reqs)
            return None

        for version in candidates:
            new_chosen = dict(chosen)
            new_chosen[pkg] = version
            new_reqs = {name: list(items) for name, items in reqs.items()}
            # Constraints contributed by the newly chosen version.
            for dep_name, dep_range in reg[pkg][version].items():
                new_reqs.setdefault(dep_name, []).append(
                    {"from": pkg, "range": dep_range}
                )
            solution = search(new_chosen, new_reqs)
            if solution is not None:
                return solution
        return None

    solution = search({}, requirements)

    if solution is not None:
        return {
            "status": "ok",
            "resolved": {pkg: solution[pkg] for pkg in sorted(solution)},
            "cycle": None,
            "conflict": None,
        }

    # A conflict prune exists -> report the deepest failed state (first
    # encountered on depth ties).
    if traces["conflicts"]:
        best = traces["conflicts"][0]
        for trace in traces["conflicts"][1:]:
            if trace["depth"] > best["depth"]:
                best = trace
        return {
            "status": "conflict",
            "resolved": None,
            "cycle": None,
            "conflict": best["conflict"],
        }

    # Every exploration was pruned by a cycle.
    if traces["cycles"]:
        return {
            "status": "cycle",
            "resolved": None,
            "cycle": traces["cycles"][0]["cycle"],
            "conflict": None,
        }

    # Defensive fallback: an empty search with no traces means an empty root.
    return {
        "status": "ok",
        "resolved": {},
        "cycle": None,
        "conflict": None,
    }


def evaluate_case(case, default_name="case"):
    """Evaluate one JSON case object into the CLI report structure."""
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise SemverError("case must have an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise SemverError("each operation must be an object")
            kind = op.get("op")
            if kind == "parse":
                try:
                    results.append(
                        {"op": "parse", "ok": True, "parsed": parse_version(op["version"])}
                    )
                except SemverError:
                    results.append({"op": "parse", "ok": False, "parsed": None})
            elif kind == "compare":
                results.append(
                    {
                        "op": "compare",
                        "result": compare_versions(op["a"], op["b"]),
                    }
                )
            elif kind == "match":
                try:
                    matched = select_versions(op["range"], op["versions"])
                    results.append(
                        {
                            "op": "match",
                            "ok": True,
                            "matched": matched,
                            "best_minimal": matched[0] if matched else None,
                            "best_highest": matched[-1] if matched else None,
                        }
                    )
                except SemverError:
                    results.append(
                        {
                            "op": "match",
                            "ok": False,
                            "matched": [],
                            "best_minimal": None,
                            "best_highest": None,
                        }
                    )
            elif kind == "resolve":
                result = resolve_dependencies(
                    op.get("root", {}),
                    op.get("registry", {}),
                    strategy=op.get("strategy", "minimal"),
                )
                results.append({"op": "resolve", **result})
            else:
                raise SemverError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except (SemverError, KeyError, TypeError) as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

