"""Bearer token verification and scope arbitration (RFC 6750 / RFC 8707)."""
import base64
import hashlib
import hmac
import json

from .extract import (
    BearerConfigError,
    build_www_authenticate,
    extract_bearer_token,
    normalize_policy,
    validate_token_store,
)


def _b64url_decode(segment):
    """Decode an unpadded or padded base64url segment."""
    if not isinstance(segment, str) or segment == "":
        raise ValueError("empty base64url segment")
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _verify_hmac_claims(token, secret):
    """Verify a compact HMAC-SHA256 token and return its JSON claims.

    Accepts the two-part compact form ``<b64url_payload>.<b64url_sig>`` and
    the three-part HS256 JWT form
    ``<b64url_hdr>.<b64url_payload>.<b64url_sig>``.  Returns ``None`` for any
    malformed token or signature mismatch.
    """
    parts = token.split(".")
    if len(parts) == 2:
        payload_segment, signature_segment = parts
        signing_input = payload_segment.encode("ascii")
    elif len(parts) == 3:
        header_segment, payload_segment, signature_segment = parts
        signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
        try:
            header = json.loads(_b64url_decode(header_segment).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return None
    else:
        return None

    try:
        expected = hmac.new(
            secret.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        provided = _b64url_decode(signature_segment)
    except (ValueError, UnicodeEncodeError):
        return None

    if not hmac.compare_digest(expected, provided):
        return None

    try:
        claims = json.loads(_b64url_decode(payload_segment).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    return claims


def _normalize_audience(raw_aud):
    """Normalize an ``aud`` claim/record field to a list of values."""
    if raw_aud is None:
        return []
    if isinstance(raw_aud, str):
        return [raw_aud]
    if isinstance(raw_aud, (list, tuple)):
        return list(raw_aud)
    return [raw_aud]


def _normalize_scopes(claims):
    """Extract granted scopes from ``scopes`` (list/str) or RFC 6749 ``scope``.

    A string scope claim is treated as a space-delimited scope list.  Order
    is preserved and duplicates are removed.
    """
    raw = claims.get("scopes", claims.get("scope", []))
    if isinstance(raw, str):
        items = raw.split()
    elif isinstance(raw, (list, tuple)):
        items = [item for item in raw if isinstance(item, str)]
    else:
        items = []
    granted = []
    seen = set()
    for item in items:
        if item not in seen:
            seen.add(item)
            granted.append(item)
    return granted


def _is_intish(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def verify_token(token, token_store=None, policy=None):
    """Verify *token* and return ``(ok, reason, claims)``.

    On success *claims* contains ``sub``, ``aud`` (list) and
    ``granted_scopes`` (list).  On failure *claims* is ``None`` and
    *reason* is one of ``unknown_token``, ``invalid_signature``,
    ``token_revoked``, ``token_not_yet_valid``, ``token_expired`` or
    ``audience_mismatch``.
    """
    pol = normalize_policy(policy)
    store = validate_token_store(token_store)

    record = store.get(token) if isinstance(store, dict) else None
    if isinstance(record, dict):
        # A store record may explicitly assert a bad signature.
        if record.get("signature_valid") is False:
            return False, "invalid_signature", None
        claims = record
    elif pol["hmac_secret"] is not None:
        claims = _verify_hmac_claims(token, pol["hmac_secret"])
        if claims is None:
            return False, "invalid_signature", None
    else:
        return False, "unknown_token", None

    # Revocation: explicit record flag, raw-token list or jti list.
    jti = claims.get("jti")
    if claims.get("revoked") is True:
        return False, "token_revoked", None
    if token in pol["revoked_tokens"]:
        return False, "token_revoked", None
    if isinstance(jti, str) and jti in pol["revoked_jtis"]:
        return False, "token_revoked", None

    # Not-before with clock skew: valid once now + skew >= nbf.
    nbf = claims.get("nbf")
    if _is_intish(nbf) and pol["now"] + pol["clock_skew"] < nbf:
        return False, "token_not_yet_valid", None

    # Expiration with clock skew: expired once now - skew >= exp.
    exp = claims.get("exp")
    if _is_intish(exp) and pol["now"] - pol["clock_skew"] >= exp:
        return False, "token_expired", None

    # RFC 8707 resource indicator: exact, case-sensitive audience match.
    aud = _normalize_audience(claims.get("aud"))
    resource = pol["resource"]
    if resource is not None and resource not in aud:
        return False, "audience_mismatch", None

    granted_scopes = _normalize_scopes(claims)
    return True, "ok", {
        "sub": claims.get("sub"),
        "aud": aud,
        "granted_scopes": granted_scopes,
        "jti": jti if isinstance(jti, str) else None,
    }


def authorize_request(request, token_store=None, policy=None):
    """Extract, verify and arbitrate scope for one request."""
    pol = normalize_policy(policy)
    realm = pol["realm"]

    ext = extract_bearer_token(request, pol)
    if not ext["ok"]:
        return {
            "allowed": False,
            "status": ext["status"],
            "error": ext["error"],
            "reason": ext["reason"],
            "source": ext["source"],
            "sub": None,
            "aud": [],
            "granted_scopes": [],
            "missing_scopes": [],
            "www_authenticate": ext["www_authenticate"],
        }

    ok, reason, claims = verify_token(
        ext["token"], token_store=token_store, policy=pol
    )
    if not ok:
        return {
            "allowed": False,
            "status": 401,
            "error": "invalid_token",
            "reason": reason,
            "source": ext["source"],
            "sub": None,
            "aud": [],
            "granted_scopes": [],
            "missing_scopes": [],
            "www_authenticate": build_www_authenticate(realm, error="invalid_token"),
        }

    # Deduplicate required scopes while preserving policy order.
    required_scopes = []
    for scope in pol["required_scopes"]:
        if scope not in required_scopes:
            required_scopes.append(scope)

    granted_scopes = claims["granted_scopes"]
    missing_scopes = [scope for scope in required_scopes
                      if scope not in granted_scopes]

    if missing_scopes:
        # RFC 6750 §3: 403 insufficient_scope with a scope challenge.
        if pol["scope_challenge_mode"] == "missing":
            challenge_scopes = missing_scopes
        else:
            challenge_scopes = required_scopes
        challenge = build_www_authenticate(
            realm,
            error="insufficient_scope",
            scope=" ".join(challenge_scopes),
        )
        return {
            "allowed": False,
            "status": 403,
            "error": "insufficient_scope",
            "reason": "insufficient_scope",
            "source": ext["source"],
            "sub": claims["sub"],
            "aud": claims["aud"],
            "granted_scopes": granted_scopes,
            "missing_scopes": missing_scopes,
            "www_authenticate": challenge,
        }

    return {
        "allowed": True,
        "status": 200,
        "error": None,
        "reason": "ok",
        "source": ext["source"],
        "sub": claims["sub"],
        "aud": claims["aud"],
        "granted_scopes": granted_scopes,
        "missing_scopes": [],
        "www_authenticate": None,
    }


def evaluate_case(case, default_name="case"):
    """Evaluate a JSON case document; schema failures become ``valid: False``."""
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    else:
        name = default_name
    try:
        if not isinstance(case, dict):
            raise BearerConfigError("case must be an object with an operations list")
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise BearerConfigError(
                "case must be an object with an operations list"
            )
        results = []
        for index, op in enumerate(operations):
            if not isinstance(op, dict):
                raise BearerConfigError(
                    f"operations[{index}] must be an object"
                )
            kind = op.get("op")
            if kind == "extract":
                out = extract_bearer_token(
                    op.get("request"), policy=op.get("policy")
                )
            elif kind == "authorize":
                out = authorize_request(
                    op.get("request"),
                    token_store=op.get("token_store"),
                    policy=op.get("policy"),
                )
            else:
                raise BearerConfigError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except BearerConfigError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

