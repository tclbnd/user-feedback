"""Basic CSP policy evaluator prototype."""
from .parser import CSPError, parse_origin, parse_policies, parse_url


def resolve_effective_directive(policy_directives, directive):
    d = directive.lower()
    if d in policy_directives:
        return d
    if "default-src" in policy_directives:
        return "default-src"
    return None


def source_matches(expr, target, doc_origin):
    e = expr.strip()
    if e == "'none'":
        return False
    if e == "*":
        return True
    if e == "'self'":
        return (
            target["scheme"] == doc_origin["scheme"]
            and target["host"] == doc_origin["host"]
            and target["port"] == doc_origin["port"]
        )
    if e.endswith(":") and "://" not in e:
        return target["scheme"] == e[:-1].lower()
    if "://" in e:
        parsed = parse_url(e)
        if parsed["scheme"] != target["scheme"]:
            return False
        host_pat, path_pat = parsed["host"] or "", parsed["path"]
    else:
        host_pat, path_pat = e.lower(), "/"
    t_host = target["host"] or ""
    if host_pat.startswith("*."):
        base = host_pat[2:]
        host_ok = t_host == base or t_host.endswith("." + base)
    else:
        host_ok = t_host == host_pat
    if not host_ok:
        return False
    if path_pat != "/":
        return target["path"].startswith(path_pat)
    return True


def evaluate_resource(document_origin, policies, requests):
    origin = parse_origin(document_origin)
    pols = parse_policies(policies)
    if not isinstance(requests, list) or not requests:
        raise CSPError("requests must be a non-empty list")
    decisions = []
    for req in requests:
        directive = req["directive"].lower()
        inline = bool(req.get("inline", False))
        target = None if inline else parse_url(req.get("url"), origin)
        violations = []
        for pol in pols:
            eff = resolve_effective_directive(pol["directives"], directive)
            if eff is None:
                continue
            sources = pol["directives"][eff]
            if inline:
                ok = "'unsafe-inline'" in sources
            else:
                ok = any(source_matches(s, target, origin) for s in sources)
            if not ok:
                violations.append({
                    "policy_index": pol["index"],
                    "disposition": pol["disposition"],
                    "effective_directive": eff,
                    "strict_dynamic_active": False,
                })
        blocked = bool(violations) and len(violations) == len(pols)
        enforced = [v["policy_index"] for v in violations] if blocked else []
        decisions.append({
            "id": req["id"],
            "directive": directive,
            "allowed": not blocked,
            "blocked": blocked,
            "enforced_violations": enforced,
            "report_only_violations": [],
            "violations": violations if blocked else [],
        })
    return {"policy_count": len(pols), "decisions": decisions}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CSPError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse":
                out = {"policies": parse_policies(op.get("policies"))}
            elif k == "evaluate":
                out = evaluate_resource(op.get("document_origin"), op.get("policies"), op.get("requests"))
            else:
                raise CSPError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except CSPError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
