"""Legacy JWS/JWT verifier implementation."""
import base64
import hashlib
import hmac
import json

HMAC_ALGS = {
    "HS256": hashlib.sha256,
    "HS384": hashlib.sha384,
    "HS512": hashlib.sha512,
}


class JwsError(ValueError):
    """Raised when a JWS/JWT token or verification policy is invalid."""


def _b64url_decode_loose(segment):
    cleaned = segment.strip()
    pad = "=" * ((4 - len(cleaned) % 4) % 4)
    return base64.urlsafe_b64decode((cleaned + pad).encode("utf-8"))


def _verify_one(token, keys, policy, now, mode="jwt"):
    if not isinstance(token, str) or not token.strip():
        raise JwsError("empty token")
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise JwsError("token must have 3 segments")
    header_b64, payload_b64, sig_b64 = parts

    try:
        header = json.loads(_b64url_decode_loose(header_b64).decode("utf-8"))
    except Exception as exc:
        raise JwsError(f"bad header: {exc}") from exc
    if not isinstance(header, dict):
        raise JwsError("header must be object")

    alg = str(header.get("alg", ""))
    kid = header.get("kid")

    if alg.lower() == "none":
        actual_alg = alg
    else:
        actual_alg = alg.upper()
        allowed = policy.get("allowed_algs") or ["HS256"]
        if actual_alg not in HMAC_ALGS or actual_alg not in [str(a).upper() for a in allowed]:
            raise JwsError(f"unsupported alg: {alg}")
        if not kid or kid not in keys:
            raise JwsError(f"unknown kid: {kid}")
        secret = base64.b64decode(keys[kid]["secret_b64"])
        signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
        expected_sig = hmac.new(secret, signing_input, HMAC_ALGS[actual_alg]).digest()
        actual_sig = _b64url_decode_loose(sig_b64)
        if actual_sig != expected_sig:
            raise JwsError("signature mismatch")

    try:
        payload_text = _b64url_decode_loose(payload_b64).decode("utf-8")
    except Exception as exc:
        raise JwsError(f"bad payload: {exc}") from exc

    claims = None
    if mode == "jwt":
        try:
            claims = json.loads(payload_text)
        except Exception as exc:
            raise JwsError(f"bad claims json: {exc}") from exc
        if not isinstance(claims, dict):
            raise JwsError("claims must be object")

        leeway = policy.get("leeway", 0)
        if "exp" in claims:
            if not (now - leeway <= claims["exp"]):
                raise JwsError("token expired")
        elif policy.get("require_exp"):
            raise JwsError("missing exp")

        if "nbf" in claims:
            if not (now + leeway > claims["nbf"]):
                raise JwsError("token not active yet")

        if policy.get("issuer") is not None and claims.get("iss") != policy["issuer"]:
            raise JwsError("issuer mismatch")
        if policy.get("subject") is not None and claims.get("sub") != policy["subject"]:
            raise JwsError("subject mismatch")

        expected_auds = policy.get("audiences")
        if expected_auds:
            aud = claims.get("aud")
            if isinstance(aud, str):
                if not any(exp_a in aud for exp_a in expected_auds):
                    raise JwsError("aud mismatch")
            elif isinstance(aud, list):
                if not any(exp_a in aud for exp_a in expected_auds):
                    raise JwsError("aud mismatch")
            else:
                raise JwsError("missing aud")

        if policy.get("require_jti") and not claims.get("jti"):
            raise JwsError("missing jti")

    return {
        "valid": True,
        "alg": actual_alg,
        "kid": kid,
        "b64": True,
        "header": header,
        "claims": claims,
        "payload_text": payload_text,
        "error": None,
    }


def verify_token(token, keys, policy, now, mode="jwt", seen_jti=None):
    """Verify a single compact JWS/JWT token."""
    return _verify_one(token, keys, policy, now, mode=mode)


def verify_case(case, default_name="case"):
    """Evaluate a verification session case dict and return the structured report."""
    name = case.get("name") or default_name if isinstance(case, dict) else default_name
    if not isinstance(case, dict):
        return {"name": name, "valid": False, "passed": 0, "failed": 0, "error": "invalid case", "results": []}
    now = case.get("now", 0)
    keys = case.get("keys") or {}
    policy = case.get("policy") or {}
    tokens = case.get("tokens") or []

    results = []
    passed = 0
    failed = 0
    for idx, item in enumerate(tokens):
        tok_id = item.get("id") or f"token_{idx}"
        mode = item.get("mode", "jwt")
        try:
            res = _verify_one(item.get("token"), keys, policy, now, mode=mode)
            res["id"] = tok_id
            results.append({
                "id": tok_id,
                "valid": True,
                "alg": res["alg"],
                "kid": res["kid"],
                "b64": res["b64"],
                "header": res["header"],
                "claims": res["claims"],
                "payload_text": res["payload_text"],
                "error": None,
            })
            passed += 1
        except Exception as exc:
            failed += 1
            results.append({
                "id": tok_id,
                "valid": False,
                "alg": None,
                "kid": None,
                "b64": None,
                "header": None,
                "claims": None,
                "payload_text": None,
                "error": str(exc),
            })

    return {
        "name": name,
        "valid": len(results) > 0 and failed == 0,
        "passed": passed,
        "failed": failed,
        "error": None,
        "results": results,
    }
