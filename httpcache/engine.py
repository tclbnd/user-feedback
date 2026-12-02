"""RFC 9110/9111 cache freshness and conditional request arbitration engine."""
import re

from .headers import (
    CacheError,
    compare_etag,
    match_vary,
    parse_cache_control,
    parse_etag,
    parse_etag_list,
    parse_http_date,
)

_SINGLE_VALUE_HEADERS = {
    "date", "age", "expires", "etag", "last-modified",
    "if-modified-since", "if-unmodified-since",
}
_AGE_RE = re.compile(r"^[0-9]+$")


def _get(headers, name):
    if not isinstance(headers, dict):
        return None
    lname = name.lower()
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == lname:
            return v
    return None


def _validate_headers(headers, where):
    if headers is None:
        return {}
    if not isinstance(headers, dict):
        raise CacheError(f"{where}: headers must be an object")
    for k, v in headers.items():
        if not isinstance(k, str):
            raise CacheError(f"{where}: header name must be a string")
        if isinstance(v, str):
            continue
        if isinstance(v, list):
            if k.lower() in _SINGLE_VALUE_HEADERS:
                raise CacheError(f"{where}: single-value header repeated: {k}")
            if not all(isinstance(x, str) for x in v):
                raise CacheError(f"{where}: header list values must be strings")
            continue
        raise CacheError(f"{where}: invalid value for header {k!r}")
    return headers


def _as_int(value, name):
    if isinstance(value, bool) or not isinstance(value, int):
        raise CacheError(f"{name} must be an integer")
    return value


def compute_age(request_time, response_time, now, date_value=None, age_value=0):
    """RFC 9111 §4.2.3 age calculation."""
    apparent_age = max(0, response_time - date_value) if date_value is not None else 0
    response_delay = response_time - request_time
    corrected_age_value = age_value + response_delay
    initial_age = max(apparent_age, corrected_age_value)
    resident_time = now - response_time
    current_age = initial_age + resident_time
    return {
        "apparent_age": apparent_age,
        "response_delay": response_delay,
        "corrected_age_value": corrected_age_value,
        "initial_age": initial_age,
        "resident_time": resident_time,
        "current_age": current_age,
    }


def evaluate_preconditions(method, request_headers, response_headers, representation_exists=True):
    """RFC 9110 §13.1 & §13.2.2 precondition evaluation, in strict order."""
    req_h = _validate_headers(request_headers, "request_headers")
    resp_h = _validate_headers(response_headers, "response_headers")
    if not isinstance(representation_exists, bool):
        raise CacheError("representation_exists must be a boolean")
    method = str(method if method is not None else "GET").upper()
    evaluated = []

    etag_raw = _get(resp_h, "etag")
    etag = parse_etag(etag_raw) if etag_raw is not None else None
    lm_raw = _get(resp_h, "last-modified")
    lm = None
    if lm_raw is not None:
        try:
            lm = parse_http_date(lm_raw)
        except CacheError:
            lm = None

    def _result(proceed, status, rule):
        return {"proceed": proceed, "status": status, "matched_rule": rule, "evaluated": evaluated}

    # Step 1: If-Match (strong comparison); success skips If-Unmodified-Since.
    im_raw = _get(req_h, "if-match")
    if im_raw is not None:
        evaluated.append("if-match")
        tags = parse_etag_list(im_raw)
        if tags == ["*"]:
            ok = representation_exists
        else:
            ok = (representation_exists and etag is not None
                  and any(compare_etag(t, etag, strong=True) for t in tags))
        if not ok:
            return _result(False, 412, "if-match")
    else:
        # Step 2: If-Unmodified-Since (invalid dates are ignored).
        ius_raw = _get(req_h, "if-unmodified-since")
        if ius_raw is not None:
            try:
                ius = parse_http_date(ius_raw)
            except CacheError:
                ius = None
            if ius is not None:
                evaluated.append("if-unmodified-since")
                if lm is not None and lm > ius:
                    return _result(False, 412, "if-unmodified-since")

    # Step 3: If-None-Match (weak comparison); non-match skips If-Modified-Since.
    inm_raw = _get(req_h, "if-none-match")
    if inm_raw is not None:
        evaluated.append("if-none-match")
        tags = parse_etag_list(inm_raw)
        if tags == ["*"]:
            matched = representation_exists
        else:
            matched = (representation_exists and etag is not None
                       and any(compare_etag(t, etag, strong=False) for t in tags))
        if matched:
            return _result(False, 304 if method in ("GET", "HEAD") else 412, "if-none-match")
    else:
        # Step 4: If-Modified-Since (GET/HEAD only; invalid dates are ignored).
        ims_raw = _get(req_h, "if-modified-since")
        if ims_raw is not None and method in ("GET", "HEAD"):
            try:
                ims = parse_http_date(ims_raw)
            except CacheError:
                ims = None
            if ims is not None:
                evaluated.append("if-modified-since")
                if lm is not None and lm <= ims:
                    return _result(False, 304, "if-modified-since")

    return _result(True, None, None)


def _freshness(resp_cc, resp_h, cache_type, date_value, response_time):
    """RFC 9111 §4.2.1: s-maxage (shared) > max-age > Expires > none."""
    if cache_type == "shared" and "s-maxage" in resp_cc:
        return resp_cc["s-maxage"], "s-maxage"
    if "max-age" in resp_cc:
        return resp_cc["max-age"], "max-age"
    expires_raw = _get(resp_h, "expires")
    if expires_raw is not None:
        try:
            expires = parse_http_date(expires_raw)
        except CacheError:
            return 0, "expires"  # invalid Expires: already expired
        baseline = date_value if date_value is not None else response_time
        return max(0, expires - baseline), "expires"
    return 0, "none"


def evaluate_cache_entry(op):
    if not isinstance(op, dict):
        raise CacheError("eval_cache op must be an object")
    cache_type = op.get("cache_type", "private")
    if cache_type not in ("shared", "private"):
        raise CacheError(f"invalid cache_type: {cache_type!r}")
    now = _as_int(op.get("now"), "now")
    request = op.get("request")
    stored = op.get("stored")
    if not isinstance(request, dict) or not isinstance(stored, dict):
        raise CacheError("request and stored must be objects")
    method = request.get("method", "GET")
    if not isinstance(method, str):
        raise CacheError("method must be a string")
    method = method.upper()
    req_h = _validate_headers(request.get("headers"), "request.headers")
    stored_req_h = _validate_headers(stored.get("request_headers"), "stored.request_headers")
    resp_h = _validate_headers(stored.get("response_headers"), "stored.response_headers")
    status = _as_int(stored.get("status", 200), "status")
    if not 100 <= status <= 599:
        raise CacheError(f"status out of range: {status}")
    request_time = _as_int(stored.get("request_time"), "request_time")
    response_time = _as_int(stored.get("response_time"), "response_time")
    if not (request_time <= response_time <= now):
        raise CacheError("require request_time <= response_time <= now")

    resp_cc = parse_cache_control(_get(resp_h, "cache-control") or "")
    req_cc = parse_cache_control(_get(req_h, "cache-control") or "")

    date_raw = _get(resp_h, "date")
    date_value = parse_http_date(date_raw) if date_raw is not None else None
    age_raw = _get(resp_h, "age")
    if age_raw is None:
        age_value = 0
    elif isinstance(age_raw, str) and _AGE_RE.match(age_raw.strip()):
        age_value = int(age_raw.strip())
    else:
        raise CacheError(f"invalid Age header: {age_raw!r}")
    etag_raw = _get(resp_h, "etag")
    if etag_raw is not None:
        parse_etag(etag_raw)  # validate
    for hn in ("if-match", "if-none-match"):
        hv = _get(req_h, hn)
        if hv is not None:
            parse_etag_list(hv)  # validate

    # Storability (RFC 9111 §3, §3.5) and field-scoped stripping.
    storable = True
    strip = set()
    if resp_cc.get("no-store"):
        storable = False
    priv = resp_cc.get("private")
    if cache_type == "shared" and priv is True:
        storable = False
    auth = _get(stored_req_h, "authorization")
    if cache_type == "shared" and auth is not None:
        auth_values = auth if isinstance(auth, list) else [auth]
        if any(a.strip() for a in auth_values):
            if not (resp_cc.get("public") or resp_cc.get("must-revalidate") or "s-maxage" in resp_cc):
                storable = False
    nc = resp_cc.get("no-cache")
    if isinstance(nc, list):
        strip.update(nc)
    if cache_type == "shared" and isinstance(priv, list):
        strip.update(priv)
    strip_headers = sorted(strip)

    vary = match_vary(stored_req_h, req_h, resp_h)
    age = compute_age(request_time, response_time, now, date_value, age_value)
    current_age = age["current_age"]
    lifetime, source = _freshness(resp_cc, resp_h, cache_type, date_value, response_time)
    is_fresh = lifetime > current_age
    remaining = lifetime - current_age

    # Arbitration.
    oic = bool(req_cc.get("only-if-cached"))
    if method not in ("GET", "HEAD"):
        decision = "RETURN_504" if oic else "BYPASS"
    elif req_cc.get("no-store"):
        decision = "RETURN_504" if oic else "BYPASS"
    elif not storable or not vary["vary_match"]:
        decision = "RETURN_504" if oic else "MISS"
    elif req_cc.get("no-cache") or resp_cc.get("no-cache") is True:
        decision = "REVALIDATE"
    else:
        req_max_age = req_cc.get("max-age")
        max_age_ok = True
        force_revalidate = False
        if req_max_age is not None:
            if req_max_age == 0:
                force_revalidate = True
            elif current_age > req_max_age:
                max_age_ok = False
        min_fresh = req_cc.get("min-fresh")
        min_fresh_ok = True
        if min_fresh is not None:
            min_fresh_ok = is_fresh and remaining >= min_fresh
        if force_revalidate:
            decision = "REVALIDATE"
        elif is_fresh and max_age_ok and min_fresh_ok:
            decision = "HIT"
        elif not is_fresh and max_age_ok and min_fresh is None:
            staleness = current_age - lifetime
            if resp_cc.get("must-revalidate") or (cache_type == "shared" and resp_cc.get("proxy-revalidate")):
                decision = "REVALIDATE"
            else:
                swr = resp_cc.get("stale-while-revalidate")
                if isinstance(swr, int) and swr > 0 and staleness < swr:
                    decision = "STALE_WHILE_REVALIDATE"
                else:
                    max_stale = req_cc.get("max-stale")
                    if max_stale == "any" or (isinstance(max_stale, int) and staleness <= max_stale):
                        decision = "STALE_HIT"
                    else:
                        decision = "REVALIDATE"
        else:
            decision = "REVALIDATE"
        if decision == "REVALIDATE" and oic:
            decision = "RETURN_504"

    served = decision in ("HIT", "STALE_HIT", "STALE_WHILE_REVALIDATE")
    precondition = None
    if served:
        precondition = evaluate_preconditions(method, req_h, resp_h, representation_exists=True)
        final_status = status if precondition["proceed"] else precondition["status"]
    elif decision == "RETURN_504":
        final_status = 504
    else:
        final_status = None

    revalidation_headers = {}
    if decision in ("REVALIDATE", "STALE_WHILE_REVALIDATE"):
        if etag_raw is not None:
            revalidation_headers["if-none-match"] = etag_raw.strip()
        lm_raw = _get(resp_h, "last-modified")
        if lm_raw is not None:
            revalidation_headers["if-modified-since"] = lm_raw.strip()

    return {
        "op": "eval_cache",
        "decision": decision,
        "status": final_status,
        "background_revalidate": decision == "STALE_WHILE_REVALIDATE",
        "storable": storable,
        "vary_fields": vary["vary_fields"],
        "vary_match": vary["vary_match"],
        "vary_mismatched_fields": vary["vary_mismatched_fields"],
        "age": age,
        "freshness_lifetime": lifetime,
        "freshness_source": source,
        "remaining_freshness": remaining,
        "is_fresh": is_fresh,
        "strip_headers": strip_headers,
        "precondition": precondition,
        "revalidation_headers": revalidation_headers,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise CacheError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict) or "op" not in op:
                raise CacheError("operation must be an object with an 'op' field")
            kind = op["op"]
            if kind == "parse_cc":
                results.append({"op": "parse_cc", "directives": parse_cache_control(op.get("value"))})
            elif kind == "eval_preconditions":
                results.append({"op": "eval_preconditions", **evaluate_preconditions(
                    op.get("method", "GET"), op.get("request_headers"), op.get("response_headers"),
                    op.get("representation_exists", True)
                )})
            elif kind == "eval_cache":
                results.append(evaluate_cache_entry(op))
            else:
                raise CacheError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except CacheError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
