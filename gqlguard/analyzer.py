"""Basic GraphQL query analyzer prototype."""
from .parser import GraphQLSyntaxError, parse_document


class GuardError(ValueError):
    """Raised on invalid input cases."""


def _walk(sels, frags, prefix, fields, used, seen):
    depth, cost = 0, 0
    for s in sels:
        if s["kind"] == "FragmentSpread":
            fn = s["name"]
            if fn in frags and fn not in seen:
                used.add(fn)
                d, c = _walk(frags[fn]["selection_set"], frags, prefix, fields, used, seen | {fn})
                depth, cost = max(depth, d), cost + c
            continue
        path = f"{prefix}.{s['name']}" if prefix else s["name"]
        fields.append(path)
        cd, cc = _walk(s["selection_set"], frags, path, fields, used, seen) if s["selection_set"] else (0, 0)
        depth, cost = max(depth, 1 + cd), cost + 1 + cc
    return depth, cost


def analyze_query(document, operation_name=None, variables=None, policy=None):
    if not isinstance(document, str):
        raise GuardError("document must be a string")
    pol = policy or {}
    try:
        ast = parse_document(document)
    except GraphQLSyntaxError:
        return {"allowed": False, "errors": ["SYNTAX_ERROR"], "operation": None, "depth": None, "complexity": None, "resolved_fields": [], "used_fragments": [], "unused_fragments": []}
    ops = [d for d in ast["definitions"] if d["kind"] == "OperationDefinition"]
    frags = {d["name"]: d for d in ast["definitions"] if d["kind"] == "FragmentDefinition"}
    if not ops:
        return {"allowed": False, "errors": ["NO_OPERATION"], "operation": None, "depth": None, "complexity": None, "resolved_fields": [], "used_fragments": [], "unused_fragments": []}
    op = next((o for o in ops if o["name"] == operation_name), ops[0]) if operation_name else ops[0]
    fields, used = [], set()
    depth, cost = _walk(op["selection_set"], frags, "", fields, used, set())
    errs = [e for e, cond in (("MAX_DEPTH_EXCEEDED", pol.get("max_depth") is not None and depth > pol["max_depth"]), ("MAX_COMPLEXITY_EXCEEDED", pol.get("max_complexity") is not None and cost > pol["max_complexity"])) if cond]
    return {"allowed": not errs, "errors": errs, "operation": {"type": op["operation"], "name": op["name"]}, "depth": depth, "complexity": cost, "resolved_fields": fields, "used_fragments": sorted(used), "unused_fragments": []}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise GuardError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse":
                try:
                    ast = parse_document(op.get("document"))
                    out = {"ok": True, "error": None, "operations": [{"type": d["operation"], "name": d["name"], "variables": []} for d in ast["definitions"] if d["kind"] == "OperationDefinition"], "fragments": [{"name": d["name"], "type_condition": d["type_condition"]} for d in ast["definitions"] if d["kind"] == "FragmentDefinition"], "extracted_args": []}
                except GraphQLSyntaxError as exc:
                    out = {"ok": False, "error": str(exc), "operations": [], "fragments": [], "extracted_args": []}
            elif k == "analyze":
                out = analyze_query(op.get("document"), op.get("operation_name"), op.get("variables"), op.get("policy"))
            else:
                raise GuardError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except GuardError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
