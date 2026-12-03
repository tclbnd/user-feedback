"""Basic Bearer token verification and authorization prototype."""
from .extract import BearerConfigError, build_www_authenticate, extract_bearer_token


def verify_token(token, token_store=None, policy=None):
    store = token_store or {}
    pol = policy or {}
    rec = store.get(token)
    if not isinstance(rec, dict):
        return False, "unknown_token", None
    now = pol.get("now", 0)
    if rec.get("exp") is not None and now > rec["exp"]:
        return False, "token_expired", None
    raw_s = rec.get("scopes", [])
    scopes = sorted(set(raw_s.split(" ") if isinstance(raw_s, str) else raw_s))
    raw_aud = rec.get("aud")
    aud = [raw_aud] if isinstance(raw_aud, str) else list(raw_aud or [])
    return True, "ok", {"sub": rec.get("sub"), "aud": aud, "granted_scopes": scopes}


def authorize_request(request, token_store=None, policy=None):
    pol = policy or {}
    realm = pol.get("realm", "api")
    ext = extract_bearer_token(request, pol)
    if not ext["ok"]:
        return {
            "allowed": False, "status": ext["status"], "error": ext["error"], "reason": ext["reason"],
            "source": ext["source"], "sub": None, "aud": [], "granted_scopes": [], "missing_scopes": [],
            "www_authenticate": ext["www_authenticate"],
        }
    ok, reason, claims = verify_token(ext["token"], token_store=token_store, policy=pol)
    if not ok:
        return {
            "allowed": False, "status": 401, "error": "invalid_token", "reason": reason,
            "source": ext["source"], "sub": None, "aud": [], "granted_scopes": [], "missing_scopes": [],
            "www_authenticate": build_www_authenticate(realm, error="invalid_token"),
        }
    req_scopes = pol.get("required_scopes", [])
    missing = [s for s in req_scopes if s not in claims["granted_scopes"]]
    if missing:
        return {
            "allowed": False, "status": 401, "error": "insufficient_scope", "reason": "insufficient_scope",
            "source": ext["source"], "sub": claims["sub"], "aud": claims["aud"],
            "granted_scopes": claims["granted_scopes"], "missing_scopes": missing,
            "www_authenticate": build_www_authenticate(realm, error="insufficient_scope"),
        }
    return {
        "allowed": True, "status": 200, "error": None, "reason": "ok", "source": ext["source"],
        "sub": claims["sub"], "aud": claims["aud"], "granted_scopes": claims["granted_scopes"],
        "missing_scopes": [], "www_authenticate": None,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise BearerConfigError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "extract":
                out = extract_bearer_token(op.get("request"), policy=op.get("policy"))
            elif k == "authorize":
                out = authorize_request(op.get("request"), token_store=op.get("token_store"), policy=op.get("policy"))
            else:
                raise BearerConfigError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except BearerConfigError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
