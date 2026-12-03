"""Basic greedy dependency solver prototype."""
from functools import cmp_to_key
from .version import SemverError, compare_versions, parse_range, parse_version, satisfies


def select_versions(expr, versions):
    matched = [v for v in versions if satisfies(v, expr)]
    matched.sort(key=cmp_to_key(compare_versions))
    return matched


def resolve_dependencies(root, registry, strategy="minimal"):
    chosen = {}
    queue = list(root.items())
    while queue:
        pkg, expr = queue.pop(0)
        if pkg in chosen:
            if not satisfies(chosen[pkg], expr):
                return {"status": "conflict", "resolved": None, "cycle": None, "conflict": {"package": pkg, "requirements": []}}
            continue
        cands = select_versions(expr, list(registry.get(pkg, {}).keys()))
        if not cands:
            return {"status": "conflict", "resolved": None, "cycle": None, "conflict": {"package": pkg, "requirements": []}}
        pick = cands[0] if strategy == "minimal" else cands[-1]
        chosen[pkg] = pick
        for dep, dep_expr in registry[pkg][pick].items():
            queue.append((dep, dep_expr))
    return {"status": "ok", "resolved": {k: chosen[k] for k in sorted(chosen)}, "cycle": None, "conflict": None}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise SemverError("case must have operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse":
                try:
                    results.append({"op": "parse", "ok": True, "parsed": parse_version(op["version"])})
                except SemverError:
                    results.append({"op": "parse", "ok": False, "parsed": None})
            elif k == "compare":
                results.append({"op": "compare", "result": compare_versions(op["a"], op["b"])})
            elif k == "match":
                try:
                    parse_range(op["range"])
                    m = select_versions(op["range"], op["versions"])
                    results.append({"op": "match", "ok": True, "matched": m, "best_minimal": m[0] if m else None, "best_highest": m[-1] if m else None})
                except SemverError:
                    results.append({"op": "match", "ok": False, "matched": [], "best_minimal": None, "best_highest": None})
            elif k == "resolve":
                res = resolve_dependencies(op["root"], op["registry"], strategy=op.get("strategy", "minimal"))
                results.append({"op": "resolve", **res})
            else:
                raise SemverError(f"unsupported op: {k!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except (SemverError, KeyError, TypeError) as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
