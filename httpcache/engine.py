"""Basic prototype cache and precondition evaluator."""
from .headers import (
    CacheError,
    compare_etag,
    match_vary,
    parse_cache_control,
    parse_http_date,
)


def _get(headers, name):
    for k, v in (headers or {}).items():
        if k.lower() == name.lower():
            return v
    return None


def compute_age(request_time, response_time, now, date_value=None, age_value=0):
    resident = now - response_time
    cur = age_value + resident
    return {
        "apparent_age": 0,
        "response_delay": 0,
        "corrected_age_value": age_value,
        "initial_age": age_value,
        "resident_time": resident,
        "current_age": cur,
    }


def evaluate_preconditions(method, request_headers, response_headers, representation_exists=True):
    req_h = request_headers or {}
    resp_h = response_headers or {}
    etag = _get(resp_h, "etag")
    lm_raw = _get(resp_h, "last-modified")
    lm = parse_http_date(lm_raw) if lm_raw else None
    evaluated = []

    im = _get(req_h, "if-match")
    if im is not None:
        evaluated.append("if-match")
        tags = [p.strip() for p in str(im).split(",") if p.strip()]
        if etag is None or not any(compare_etag(t, etag, strong=True) for t in tags):
            return {"proceed": False, "status": 412, "matched_rule": "if-match", "evaluated": evaluated}

    ius = _get(req_h, "if-unmodified-since")
    if ius is not None:
        evaluated.append("if-unmodified-since")
        if lm is not None and lm > parse_http_date(ius):
            return {"proceed": False, "status": 412, "matched_rule": "if-unmodified-since", "evaluated": evaluated}

    inm = _get(req_h, "if-none-match")
    if inm is not None:
        evaluated.append("if-none-match")
        tags = [p.strip() for p in str(inm).split(",") if p.strip()]
        if etag is not None and any(compare_etag(t, etag, strong=False) for t in tags):
            return {"proceed": False, "status": 304, "matched_rule": "if-none-match", "evaluated": evaluated}

    ims = _get(req_h, "if-modified-since")
    if ims is not None:
        evaluated.append("if-modified-since")
        if lm is not None and lm <= parse_http_date(ims):
            return {"proceed": False, "status": 304, "matched_rule": "if-modified-since", "evaluated": evaluated}

    return {"proceed": True, "status": None, "matched_rule": None, "evaluated": evaluated}


def evaluate_cache_entry(op):
    now = op.get("now", 0)
    request = op.get("request") or {}
    stored = op.get("stored") or {}
    method = str(request.get("method", "GET")).upper()
    req_h = request.get("headers") or {}
    stored_req_h = stored.get("request_headers") or {}
    resp_h = stored.get("response_headers") or {}
    resp_cc = parse_cache_control(_get(resp_h, "cache-control") or "")

    age_raw = _get(resp_h, "age")
    age_val = int(age_raw) if age_raw is not None else 0
    age = compute_age(stored.get("request_time", 0), stored.get("response_time", 0), now, age_value=age_val)
    vary = match_vary(stored_req_h, req_h, resp_h)

    storable = not bool(resp_cc.get("no-store"))
    if isinstance(resp_cc.get("max-age"), int):
        lifetime, source = resp_cc["max-age"], "max-age"
    else:
        lifetime, source = 0, "none"

    remaining = lifetime - age["current_age"]
    is_fresh = lifetime >= age["current_age"]

    if method not in ("GET", "HEAD"):
        decision = "BYPASS"
    elif not storable or not vary["vary_match"]:
        decision = "MISS"
    elif is_fresh:
        decision = "HIT"
    else:
        decision = "REVALIDATE"

    precondition = None
    if decision == "HIT":
        precondition = evaluate_preconditions(method, req_h, resp_h, representation_exists=True)
        status = stored.get("status", 200) if precondition["proceed"] else precondition["status"]
    else:
        status = None

    return {
        "op": "eval_cache",
        "decision": decision,
        "status": status,
        "background_revalidate": False,
        "storable": storable,
        "vary_fields": vary["vary_fields"],
        "vary_match": vary["vary_match"],
        "vary_mismatched_fields": vary["vary_mismatched_fields"],
        "age": age,
        "freshness_lifetime": lifetime,
        "freshness_source": source,
        "remaining_freshness": remaining,
        "is_fresh": is_fresh,
        "strip_headers": [],
        "precondition": precondition,
        "revalidation_headers": {},
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CacheError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            kind = op["op"]
            if kind == "parse_cc":
                results.append({"op": "parse_cc", "directives": parse_cache_control(op["value"])})
            elif kind == "eval_preconditions":
                results.append({"op": "eval_preconditions", **evaluate_preconditions(
                    op.get("method", "GET"), op.get("request_headers"), op.get("response_headers"), op.get("representation_exists", True)
                )})
            elif kind == "eval_cache":
                results.append(evaluate_cache_entry(op))
            else:
                raise CacheError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except CacheError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
