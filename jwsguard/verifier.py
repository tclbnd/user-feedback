"""Strict RFC 7515 / RFC 7519 / RFC 7797 compact JWS/JWT verifier.

The verifier intentionally refuses to "repair" input:

  * Non-canonical Base64URL (padding, foreign alphabet, non-zero trailing
    bits, impossible lengths) is rejected rather than silently decoded.
  * Protected headers and claims are parsed rejecting duplicate keys and
    ``NaN``/``Infinity``.
  * ``alg`` ``none`` (in any case) and algorithms outside the policy
    whitelist are refused, and keys are bound to their declared algorithm.
  * RFC 7797 unencoded payloads (``b64: false``) and the RFC 7515 section
    4.1.11 ``crit`` extension policy are enforced together.
  * RFC 7519 NumericDate boundaries are evaluated exactly, and session
    scoped ``jti`` replay protection only records tokens that fully pass.
"""
import base64
import binascii
import hashlib
import hmac
import json
import math
import string

HMAC_ALGS = {
    "HS256": hashlib.sha256,
    "HS384": hashlib.sha384,
    "HS512": hashlib.sha512,
}

# RFC 7515 section 4.1.11: these header parameter names MUST NOT appear in
# the "crit" list because they are always understood.
STANDARD_HEADER_PARAMS = frozenset(
    {
        "alg",
        "jku",
        "jwk",
        "kid",
        "x5u",
        "x5c",
        "x5t",
        "x5t#S256",
        "typ",
        "cty",
        "crit",
    }
)

DEFAULT_ALLOWED_ALGS = ("HS256",)
DEFAULT_SUPPORTED_CRIT = ("b64",)

_B64URL_ALPHABET = frozenset(string.ascii_letters + string.digits + "-_")
_MODES = ("jwt", "jws")


class JwsError(ValueError):
    """Raised when a JWS/JWT token or verification policy is invalid."""


# ---------------------------------------------------------------------------
# Primitive helpers
# ---------------------------------------------------------------------------


def _b64url_decode(segment, what="segment"):
    """Decode strict unpadded Base64URL (RFC 7515 section 2).

    Rejects padding, the standard Base64 alphabet (``+``/``/``), whitespace,
    lengths congruent to 1 modulo 4 and non-zero trailing padding bits.
    """
    if not isinstance(segment, str):
        raise JwsError(f"{what} must be a string")
    for char in segment:
        if char not in _B64URL_ALPHABET:
            raise JwsError(f"{what} is not valid unpadded Base64URL")
    if len(segment) % 4 == 1:
        raise JwsError(f"{what} has an invalid Base64URL length")
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError) as exc:  # pragma: no cover - defensive
        raise JwsError(f"{what} is not valid Base64URL: {exc}") from exc
    # Canonical re-encoding must reproduce the input exactly; otherwise the
    # final partial group carried non-zero padding bits.
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != segment:
        raise JwsError(f"{what} has non-zero trailing bits")
    return raw


def _reject_json_constant(value):
    raise JwsError(f"non-finite JSON number {value!r} is not allowed")


def _pairs_without_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise JwsError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _json_loads_strict(text, what):
    """Parse JSON rejecting duplicate object keys and NaN/Infinity."""
    try:
        value = json.loads(
            text,
            object_pairs_hook=_pairs_without_duplicates,
            parse_constant=_reject_json_constant,
        )
    except JwsError:
        raise
    except (ValueError, TypeError) as exc:
        raise JwsError(f"invalid {what} JSON: {exc}") from exc
    _reject_non_finite_numbers(value, what)
    return value


def _reject_non_finite_numbers(value, what):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise JwsError(f"{what} contains a non-finite number")
    elif isinstance(value, dict):
        for item in value.values():
            _reject_non_finite_numbers(item, what)
    elif isinstance(value, list):
        for item in value:
            _reject_non_finite_numbers(item, what)


def _decode_utf8(raw, what):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JwsError(f"{what} is not valid UTF-8: {exc}") from exc


def _is_finite_number(value):
    """True for int/float values that are not booleans and are finite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not isinstance(value, float) or math.isfinite(value)


def _is_non_empty_string(value):
    return isinstance(value, str) and value != ""


# ---------------------------------------------------------------------------
# Policy / key / session normalization
# ---------------------------------------------------------------------------


def _normalize_policy(policy):
    if policy is None:
        policy = {}
    if not isinstance(policy, dict):
        raise JwsError("policy must be an object")

    raw_algs = policy.get("allowed_algs", list(DEFAULT_ALLOWED_ALGS))
    if not isinstance(raw_algs, list) or not raw_algs:
        raise JwsError("policy.allowed_algs must be a non-empty array")
    allowed_algs = set()
    for item in raw_algs:
        if not _is_non_empty_string(item):
            raise JwsError("policy.allowed_algs entries must be non-empty strings")
        candidate = item.strip().upper()
        # "none" (any case) is never acceptable; naming it is a policy error
        # rather than something to silently drop.
        if candidate == "NONE":
            raise JwsError('policy.allowed_algs must not include "none"')
        if candidate not in HMAC_ALGS:
            raise JwsError(f"unsupported algorithm in policy.allowed_algs: {item!r}")
        allowed_algs.add(candidate)

    leeway = policy.get("leeway", 0)
    if not _is_finite_number(leeway) or leeway < 0:
        raise JwsError("policy.leeway must be a finite number >= 0")

    max_age = policy.get("max_age")
    if max_age is not None and (not _is_finite_number(max_age) or max_age < 0):
        raise JwsError("policy.max_age must be null or a finite number >= 0")

    issuer = policy.get("issuer")
    if issuer is not None and not isinstance(issuer, str):
        raise JwsError("policy.issuer must be a string")

    subject = policy.get("subject")
    if subject is not None and not isinstance(subject, str):
        raise JwsError("policy.subject must be a string")

    audiences = policy.get("audiences")
    if audiences is not None:
        if not isinstance(audiences, list) or any(
            not isinstance(aud, str) for aud in audiences
        ):
            raise JwsError("policy.audiences must be an array of strings")

    require_exp = policy.get("require_exp", False)
    if not isinstance(require_exp, bool):
        raise JwsError("policy.require_exp must be a boolean")

    require_jti = policy.get("require_jti", False)
    if not isinstance(require_jti, bool):
        raise JwsError("policy.require_jti must be a boolean")

    replay_protection = policy.get("replay_protection", False)
    if not isinstance(replay_protection, bool):
        raise JwsError("policy.replay_protection must be a boolean")

    supported_crit = policy.get("supported_crit", list(DEFAULT_SUPPORTED_CRIT))
    if not isinstance(supported_crit, list) or any(
        not isinstance(name, str) for name in supported_crit
    ):
        raise JwsError("policy.supported_crit must be an array of strings")

    return {
        "allowed_algs": frozenset(allowed_algs),
        "leeway": leeway,
        "max_age": max_age,
        "issuer": issuer,
        "subject": subject,
        "audiences": tuple(audiences) if audiences else tuple(),
        "require_exp": require_exp,
        "require_jti": require_jti,
        "replay_protection": replay_protection,
        "supported_crit": frozenset(supported_crit),
    }


def _decode_secret(entry):
    if not isinstance(entry, dict):
        raise JwsError("key entry must be an object")
    secret_b64 = entry.get("secret_b64")
    if not _is_non_empty_string(secret_b64):
        raise JwsError("key secret_b64 must be a non-empty string")
    try:
        secret = base64.b64decode(secret_b64.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise JwsError(f"key secret_b64 is not valid Base64: {exc}") from exc
    if not secret:
        raise JwsError("key secret_b64 decodes to an empty secret")
    return secret


def _lookup_key(keys, kid, alg):
    if not isinstance(keys, dict):
        raise JwsError("keys must be an object")
    if not _is_non_empty_string(kid):
        raise JwsError("header kid must be a non-empty string")
    if kid not in keys:
        raise JwsError(f"unknown kid {kid!r}")
    entry = keys[kid]
    if not isinstance(entry, dict):
        raise JwsError(f"key {kid!r} must be an object")
    declared_alg = entry.get("alg")
    if declared_alg is not None:
        if not isinstance(declared_alg, str) or declared_alg.upper() != alg:
            raise JwsError(f"key {kid!r} is not bound to algorithm {alg!r}")
    return _decode_secret(entry)


def _normalize_now(now):
    if not _is_finite_number(now):
        raise JwsError("session now must be a finite number")
    return now


# ---------------------------------------------------------------------------
# Header validation (RFC 7515 + RFC 7797)
# ---------------------------------------------------------------------------


def _validate_crit(header, policy):
    """Validate the ``crit`` header parameter and return its contents."""
    if "crit" not in header:
        return None
    crit = header["crit"]
    if not isinstance(crit, list) or not crit:
        raise JwsError("crit must be a non-empty array of strings")
    seen = set()
    for name in crit:
        if not _is_non_empty_string(name):
            raise JwsError("crit entries must be non-empty strings")
        if name in seen:
            raise JwsError(f"crit contains duplicate entry {name!r}")
        seen.add(name)
        if name in STANDARD_HEADER_PARAMS:
            raise JwsError(f"crit must not reference standard header {name!r}")
        if name not in policy["supported_crit"]:
            raise JwsError(f"unsupported critical header {name!r}")
        if name not in header:
            raise JwsError(f"critical header {name!r} is missing")
    return crit


def _resolve_b64(header, crit):
    """Apply RFC 7797 ``b64`` rules and return the effective flag."""
    if "b64" not in header:
        return True
    value = header["b64"]
    if not isinstance(value, bool):
        raise JwsError("b64 header must be a JSON boolean")
    if value is False and (not isinstance(crit, list) or "b64" not in crit):
        raise JwsError("b64: false requires 'b64' in the crit header")
    return value


# ---------------------------------------------------------------------------
# Claims validation (RFC 7519)
# ---------------------------------------------------------------------------


def _numeric_date(claims, name):
    if name not in claims:
        return None
    value = claims[name]
    if not _is_finite_number(value):
        raise JwsError(f"claim {name!r} must be a finite number")
    return value


def _audience_matches(claims, expected):
    if "aud" not in claims:
        raise JwsError("missing aud")
    aud = claims["aud"]
    if isinstance(aud, str):
        presented = [aud]
    elif isinstance(aud, list) and all(isinstance(item, str) for item in aud):
        presented = aud
    else:
        raise JwsError("aud must be a string or an array of strings")
    # Exact StringOrURI comparison; substring matches are never accepted.
    if not any(item in expected for item in presented):
        raise JwsError("aud mismatch")


def _validate_claims(claims, policy, now, require_jti):
    leeway = policy["leeway"]

    exp = _numeric_date(claims, "exp")
    nbf = _numeric_date(claims, "nbf")
    iat = _numeric_date(claims, "iat")

    if exp is not None:
        # RFC 7519: the current time MUST be before exp; the boundary itself
        # is already expired.
        if not (now - leeway < exp):
            raise JwsError("token expired")
    elif policy["require_exp"]:
        raise JwsError("missing exp")

    if nbf is not None and not (now + leeway >= nbf):
        raise JwsError("token not active yet")

    if iat is not None and not (iat <= now + leeway):
        raise JwsError("token issued in the future")

    if policy["max_age"] is not None:
        if iat is None:
            raise JwsError("missing iat required by max_age")
        if not (now - iat <= policy["max_age"] + leeway):
            raise JwsError("token is older than max_age")

    if policy["issuer"] is not None and claims.get("iss") != policy["issuer"]:
        raise JwsError("issuer mismatch")

    if policy["subject"] is not None and claims.get("sub") != policy["subject"]:
        raise JwsError("subject mismatch")

    if policy["audiences"]:
        _audience_matches(claims, policy["audiences"])

    jti = claims.get("jti")
    if jti is not None and not isinstance(jti, str):
        raise JwsError("jti must be a string")
    if require_jti and not _is_non_empty_string(jti):
        raise JwsError("missing jti")


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------


def _verify_one(token, keys, policy, now, mode):
    if not isinstance(token, str):
        raise JwsError("token must be a string")
    if token == "":
        raise JwsError("empty token")
    if mode not in _MODES:
        raise JwsError(f"unsupported token mode {mode!r}")

    parts = token.split(".")
    if len(parts) != 3:
        raise JwsError("token must have exactly 3 segments")
    header_b64, payload_segment, signature_b64 = parts

    header = _json_loads_strict(
        _decode_utf8(_b64url_decode(header_b64, "header"), "header"), "header"
    )
    if not isinstance(header, dict):
        raise JwsError("header must be a JSON object")

    alg = header.get("alg")
    if not _is_non_empty_string(alg):
        raise JwsError("header alg must be a non-empty string")
    if alg.strip().lower() == "none":
        raise JwsError('algorithm "none" is forbidden')
    if alg not in policy["allowed_algs"]:
        raise JwsError(f"algorithm {alg!r} is not allowed")

    crit = _validate_crit(header, policy)
    b64 = _resolve_b64(header, crit)

    if b64:
        payload_bytes = _b64url_decode(payload_segment, "payload")
        signing_input = (
            header_b64.encode("ascii") + b"." + payload_segment.encode("ascii")
        )
    else:
        # RFC 7797 section 5.2: the raw octets are signed verbatim, and a
        # '.', which would be ambiguous in compact serialization, is illegal.
        if "." in payload_segment:
            raise JwsError("unencoded payload must not contain '.'")
        try:
            payload_bytes = payload_segment.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise JwsError(f"unencoded payload is not valid UTF-8: {exc}") from exc
        signing_input = header_b64.encode("ascii") + b"." + payload_bytes

    kid = header.get("kid")
    secret = _lookup_key(keys, kid, alg)

    expected_signature = hmac.new(secret, signing_input, HMAC_ALGS[alg]).digest()
    actual_signature = _b64url_decode(signature_b64, "signature")
    if not hmac.compare_digest(actual_signature, expected_signature):
        raise JwsError("signature mismatch")

    payload_text = _decode_utf8(payload_bytes, "payload")

    claims = None
    if mode == "jwt":
        claims = _json_loads_strict(payload_text, "claims")
        if not isinstance(claims, dict):
            raise JwsError("claims must be a JSON object")
        _validate_claims(
            claims,
            policy,
            now,
            require_jti=policy["require_jti"] or policy["replay_protection"],
        )

    return {
        "valid": True,
        "alg": alg,
        "kid": kid,
        "b64": b64,
        "header": header,
        "claims": claims,
        "payload_text": payload_text,
        "error": None,
    }


def _verify_token(token, keys, policy, now, mode, seen_jti):
    result = _verify_one(token, keys, policy, now, mode)

    if mode == "jwt" and policy["replay_protection"]:
        if seen_jti is None:
            seen_jti = set()
        jti = result["claims"]["jti"]
        if jti in seen_jti:
            raise JwsError(f"replay detected for jti {jti!r}")
        # Only tokens that passed every check may enter the replay cache.
        seen_jti.add(jti)

    return result


def verify_token(token, keys, policy, now, mode="jwt", seen_jti=None):
    """Verify one compact JWS/JWT token against a policy.

    ``seen_jti`` may be a set shared across calls within a session so that
    successfully verified JWT identifiers cannot be replayed.
    """
    return _verify_token(
        token,
        keys,
        _normalize_policy(policy),
        _normalize_now(now),
        mode,
        seen_jti,
    )


# ---------------------------------------------------------------------------
# Session (case) evaluation
# ---------------------------------------------------------------------------


def _failure_result(tok_id, error):
    return {
        "id": tok_id,
        "valid": False,
        "alg": None,
        "kid": None,
        "b64": None,
        "header": None,
        "claims": None,
        "payload_text": None,
        "error": error,
    }


def _config_report(name, error):
    return {
        "name": name,
        "valid": False,
        "passed": 0,
        "failed": 0,
        "error": error,
        "results": [],
    }


def verify_case(case, default_name="case"):
    """Evaluate a verification session case dict and return the report."""
    if not isinstance(case, dict):
        return _config_report(default_name, "case must be a JSON object")

    name = case.get("name")
    if not _is_non_empty_string(name):
        name = default_name

    if "now" not in case:
        return _config_report(name, "session now is required")
    try:
        now = _normalize_now(case["now"])
    except JwsError as exc:
        return _config_report(name, str(exc))

    keys = case.get("keys")
    if not isinstance(keys, dict):
        return _config_report(name, "keys must be an object")

    policy = case.get("policy")
    if not isinstance(policy, dict):
        return _config_report(name, "policy must be an object")
    try:
        policy = _normalize_policy(policy)
    except JwsError as exc:
        return _config_report(name, str(exc))

    tokens = case.get("tokens")
    if not isinstance(tokens, list):
        return _config_report(name, "tokens must be an array")

    results = []
    passed = 0
    failed = 0
    seen_jti = set()

    for index, item in enumerate(tokens):
        tok_id = f"token_{index}"
        if isinstance(item, dict) and _is_non_empty_string(item.get("id")):
            tok_id = item["id"]

        if not isinstance(item, dict):
            failed += 1
            results.append(_failure_result(tok_id, "token entry must be an object"))
            continue

        mode = item.get("mode", "jwt")
        if mode not in _MODES:
            failed += 1
            results.append(_failure_result(tok_id, f"unsupported token mode {mode!r}"))
            continue

        try:
            verified = _verify_token(
                item.get("token"), keys, policy, now, mode, seen_jti
            )
        except JwsError as exc:
            failed += 1
            results.append(_failure_result(tok_id, str(exc)))
            continue
        except Exception as exc:  # pragma: no cover - defensive catch-all
            failed += 1
            results.append(_failure_result(tok_id, f"verification failed: {exc}"))
            continue

        passed += 1
        results.append(
            {
                "id": tok_id,
                "valid": True,
                "alg": verified["alg"],
                "kid": verified["kid"],
                "b64": verified["b64"],
                "header": verified["header"],
                "claims": verified["claims"],
                "payload_text": verified["payload_text"],
                "error": None,
            }
        )

    return {
        "name": name,
        "valid": len(results) > 0 and failed == 0,
        "passed": passed,
        "failed": failed,
        "error": None,
        "results": results,
    }
