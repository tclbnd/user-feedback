"""Basic CORS policy evaluation prototype."""
from .origin import CorsError, is_same_origin, parse_origin

SAFE_METHODS = {"GET", "HEAD", "POST"}


def _get_header(headers, name):
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return ", ".join(v) if isinstance(v, list) else v
    return None


def is_cors_safelisted_request(method, headers):
    return method in SAFE_METHODS and all(
        k.lower() in ("origin", "accept", "accept-language", "content-language", "content-type") for k in headers
    )


def evaluate_cors(policy, request):
    if not isinstance(policy, dict) or not isinstance(request, dict):
        raise CorsError("policy and request must be objects")
    method = request.get("method", "")
    headers = request.get("headers", {})
    raw_origin = _get_header(headers, "Origin")
    if raw_origin is None:
        return {"kind": "no_origin", "allowed": True, "status": 200, "reason": None, "origin": None, "headers": {}, "vary": []}

    parsed = parse_origin(raw_origin)
    origin = parsed["serialized"]
    target = policy.get("target_origin")
    if target and is_same_origin(origin, target):
        return {"kind": "same_origin", "allowed": True, "status": 200, "reason": None, "origin": origin, "headers": {}, "vary": []}

    allowed_origins = list(policy.get("allowed_origins", []))
    allow_creds = bool(policy.get("allow_credentials", False))
    acrm = _get_header(headers, "Access-Control-Request-Method")
    kind = "cors_preflight" if method == "OPTIONS" else ("cors_simple" if is_cors_safelisted_request(method, headers) else "cors_actual")
    acao = "*" if "*" in allowed_origins else (origin if origin in allowed_origins else None)
    if acao is None:
        return {"kind": kind, "allowed": False, "status": 403, "reason": "origin_not_allowed", "origin": origin, "headers": {}, "vary": []}

    resp_headers = {"Access-Control-Allow-Origin": acao}
    vary = ["Origin"] if acao != "*" else []
    if allow_creds:
        resp_headers["Access-Control-Allow-Credentials"] = "true"

    if kind == "cors_preflight":
        methods = sorted(set(policy.get("allowed_methods", ["GET", "HEAD", "POST"])))
        if acrm and acrm not in methods:
            return {"kind": kind, "allowed": False, "status": 403, "reason": "method_not_allowed", "origin": origin, "headers": {}, "vary": []}
        resp_headers["Access-Control-Allow-Methods"] = ", ".join(methods)
        allow_hdrs = sorted(h.lower() for h in policy.get("allowed_headers", []))
        if allow_hdrs:
            resp_headers["Access-Control-Allow-Headers"] = ", ".join(allow_hdrs)
        if policy.get("max_age") is not None:
            resp_headers["Access-Control-Max-Age"] = str(policy["max_age"])
        vary.extend(["Access-Control-Request-Method", "Access-Control-Request-Headers"])
        resp_headers["Vary"] = ", ".join(vary)
        return {"kind": kind, "allowed": True, "status": 204, "reason": None, "origin": origin, "headers": resp_headers, "vary": vary}

    exposed = sorted(h.lower() for h in policy.get("exposed_headers", []))
    if exposed:
        resp_headers["Access-Control-Expose-Headers"] = ", ".join(exposed)
    if vary:
        resp_headers["Vary"] = ", ".join(vary)
    return {"kind": kind, "allowed": True, "status": 200, "reason": None, "origin": origin, "headers": resp_headers, "vary": vary}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CorsError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            kind = op.get("op")
            if kind == "parse_origin":
                p = parse_origin(op.get("origin"))
                tgt = op.get("target_origin")
                same = is_same_origin(op.get("origin"), tgt) if tgt is not None else None
                results.append({"op": "parse_origin", **p, "same_origin": same})
            elif kind == "evaluate":
                out = evaluate_cors(op.get("policy"), op.get("request"))
                results.append({"op": "evaluate", **out})
            else:
                raise CorsError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except CorsError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
