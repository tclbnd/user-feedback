"""Fetch Standard CORS policy engine for ``corsgate``.

Implements strict Origin authorization (with credentials safety), simple
request classification, OPTIONS preflight arbitration (method / request
header / max-age rules) and canonical ``Vary`` generation.  The public entry
points are :func:`evaluate_cors` (pure policy evaluation) and
:func:`evaluate_case` (JSON-fixture / CLI case envelope).
"""

import re

from .origin import (
    CorsError,
    HTTP_TOKEN_RE,
    is_same_origin,
    normalize_vary,
    parse_origin,
)

__all__ = [
    "evaluate_case",
    "evaluate_cors",
    "is_cors_safelisted_request",
]

SAFE_METHODS = ("GET", "HEAD", "POST")
SIMPLE_METHODS = frozenset(SAFE_METHODS)

# Request headers that may appear on a CORS-safelisted *actual* request
# (Content-Type additionally needs a safelisted media essence).
SIMPLE_REQUEST_HEADERS = frozenset(
    {"accept", "accept-language", "content-language", "content-type"}
)

# Headers that are automatically permitted in a preflight's
# Access-Control-Request-Headers list without being configured.  Note that
# ``content-type`` is deliberately NOT here: a preflight always has to list
# it explicitly (or rely on the non-credentialed wildcard, which still never
# covers ``authorization``).
PREFLIGHT_SAFELIST_HEADERS = frozenset(
    {"accept", "accept-language", "content-language"}
)

SAFE_CONTENT_TYPES = frozenset(
    {
        "application/x-www-form-urlencoded",
        "multipart/form-data",
        "text/plain",
    }
)

# Accept-Language / Content-Language allowed character set per the Fetch
# safelist (letters, digits and a small punctuation set including space).
_LANGUAGE_VALUE_RE = re.compile(r"^[0-9A-Za-z *,\-.;=]*$")

MAX_SAFE_HEADER_VALUE_BYTES = 128
DEFAULT_MAX_AGE_CAP = 86400

ORIGIN_HEADER = "Origin"
ACRM_HEADER = "Access-Control-Request-Method"
ACRH_HEADER = "Access-Control-Request-Headers"


# ---------------------------------------------------------------------------
# Header / request classification helpers
# ---------------------------------------------------------------------------


def _raw_header(headers, name):
    """Return the raw value of ``name`` (case-insensitive).

    The value is a ``str``, a ``list[str]`` or ``None`` when absent.  Schema
    validation guarantees there are no keys differing only by case.
    """
    target = name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == target:
            return value
    return None


def _header_value_is_safe(name_lower, value):
    """Check one header value against the CORS-safelisted value rules."""
    if not isinstance(value, str):
        return False
    # At most 128 UTF-8 bytes.
    if len(value.encode("utf-8", errors="strict")) > MAX_SAFE_HEADER_VALUE_BYTES:
        return False
    # No forbidden control bytes: C0 controls except horizontal tab, and DEL.
    for ch in value:
        code = ord(ch)
        if code == 0x7F or (code < 0x20 and ch != "\t"):
            return False
    if name_lower in ("accept-language", "content-language"):
        if not _LANGUAGE_VALUE_RE.match(value):
            return False
    if name_lower == "content-type":
        essence = value.split(";", 1)[0].strip().lower()
        if essence not in SAFE_CONTENT_TYPES:
            return False
    return True


def is_cors_safelisted_request(method, headers):
    """Return whether ``(method, headers)`` is a Fetch CORS-safelisted request.

    A safelisted request uses ``GET``/``HEAD``/``POST``, only the four
    safelisted header names (``Origin`` itself is ignored here), bounded
    control-free header values, the restricted language character set for
    language headers and one of the three safelisted media types for
    ``Content-Type`` (parameters are ignored).
    """
    if not isinstance(method, str) or method not in SIMPLE_METHODS:
        return False
    if not isinstance(headers, dict):
        return False
    for name, raw_value in headers.items():
        if not isinstance(name, str):
            return False
        name_lower = name.lower()
        if name_lower == ORIGIN_HEADER.lower():
            continue
        if name_lower not in SIMPLE_REQUEST_HEADERS:
            return False
        values = raw_value if isinstance(raw_value, list) else [raw_value]
        for value in values:
            if not _header_value_is_safe(name_lower, value):
                return False
    return True


# ---------------------------------------------------------------------------
# Schema / policy normalization
# ---------------------------------------------------------------------------


def _validate_headers_schema(headers):
    if not isinstance(headers, dict):
        raise CorsError("request.headers must be a dict")
    seen = set()
    for name, value in headers.items():
        if not isinstance(name, str) or not name:
            raise CorsError("request header names must be non-empty strings")
        key = name.lower()
        if key in seen:
            raise CorsError(
                f"duplicate request header name differing only by case: {name!r}"
            )
        seen.add(key)
        if isinstance(value, str):
            continue
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            continue
        raise CorsError(
            f"request header {name!r} value must be a string or a list of strings"
        )


def _parse_token_list(raw, field_name):
    """Validate a policy list whose entries are ``"*"`` or HTTP tokens."""
    if not isinstance(raw, list):
        raise CorsError(f"policy.{field_name} must be a list")
    wildcard = False
    concrete = []
    for entry in raw:
        if not isinstance(entry, str):
            raise CorsError(f"policy.{field_name} entries must be strings")
        if entry == "*":
            wildcard = True
        elif HTTP_TOKEN_RE.match(entry):
            concrete.append(entry)
        else:
            raise CorsError(
                f"policy.{field_name} entry {entry!r} must be '*' or a valid HTTP token"
            )
    return wildcard, concrete


def _parse_vary_tokens(raw):
    if isinstance(raw, str):
        pieces = raw.split(",")
    elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        pieces = []
        for item in raw:
            pieces.extend(item.split(","))
    else:
        raise CorsError("policy.existing_vary must be a string or a list of strings")
    return [piece.strip() for piece in pieces if piece.strip()]


def _validate_policy(policy):
    if not isinstance(policy, dict):
        raise CorsError("policy must be an object")

    target_origin = policy.get("target_origin")
    if target_origin is not None:
        if not isinstance(target_origin, str):
            raise CorsError("policy.target_origin must be a string or null")
        target_parsed = parse_origin(target_origin)
        if not target_parsed["valid"] or target_parsed["is_null"]:
            raise CorsError(
                "policy.target_origin must be a valid non-'null' origin"
            )

    allowed_origins = policy.get("allowed_origins", [])
    if not isinstance(allowed_origins, list):
        raise CorsError("policy.allowed_origins must be a list")
    origins_wildcard = False
    concrete_origins = set()
    for entry in allowed_origins:
        if not isinstance(entry, str):
            raise CorsError("policy.allowed_origins entries must be strings")
        if entry == "*":
            origins_wildcard = True
        elif entry == "null":
            concrete_origins.add("null")
        else:
            parsed = parse_origin(entry)
            if not parsed["valid"]:
                raise CorsError(f"invalid allowed origin entry: {entry!r}")
            if parsed["is_null"]:
                concrete_origins.add("null")
            else:
                concrete_origins.add(parsed["serialized"])

    allow_credentials = bool(policy.get("allow_credentials", False))

    methods_wildcard, concrete_methods = _parse_token_list(
        policy.get("allowed_methods", list(SAFE_METHODS)), "allowed_methods"
    )
    headers_wildcard, concrete_allowed_headers = _parse_token_list(
        policy.get("allowed_headers", []), "allowed_headers"
    )
    exposed_wildcard, concrete_exposed = _parse_token_list(
        policy.get("exposed_headers", []), "exposed_headers"
    )

    max_age = policy.get("max_age")
    if max_age is not None:
        if isinstance(max_age, bool) or not isinstance(max_age, int):
            raise CorsError("policy.max_age must be a non-negative integer or null")
        if max_age < 0:
            raise CorsError("policy.max_age must be non-negative")

    max_age_cap = policy.get("max_age_cap", DEFAULT_MAX_AGE_CAP)
    if isinstance(max_age_cap, bool) or not isinstance(max_age_cap, int) or max_age_cap <= 0:
        raise CorsError("policy.max_age_cap must be a positive integer")

    existing_vary = _parse_vary_tokens(policy.get("existing_vary", []))

    return {
        "target_origin": target_origin,
        "origins_wildcard": origins_wildcard,
        "concrete_origins": concrete_origins,
        "allow_credentials": allow_credentials,
        "methods_wildcard": methods_wildcard,
        "concrete_methods": concrete_methods,
        "headers_wildcard": headers_wildcard,
        "concrete_headers_lower": sorted({h.lower() for h in concrete_allowed_headers}),
        "exposed_wildcard": exposed_wildcard,
        "concrete_exposed_lower": sorted({h.lower() for h in concrete_exposed}),
        "max_age": max_age,
        "max_age_cap": max_age_cap,
        "existing_vary": existing_vary,
    }


# ---------------------------------------------------------------------------
# Result / Vary construction
# ---------------------------------------------------------------------------


def _result(kind, allowed, status, reason, origin, headers):
    return {
        "kind": kind,
        "allowed": allowed,
        "status": status,
        "reason": reason,
        "origin": origin,
        "headers": headers,
        "vary": [],
    }


def _attach_vary(result, cfg, reflection_emitted):
    """Compute the normalized ``Vary`` list and mirror it into headers."""
    kind = result["kind"]
    tokens = list(cfg["existing_vary"])
    if kind in ("cors_simple", "cors_actual", "cors_preflight"):
        # Origin discriminator is needed when we reflected a specific origin
        # or when the policy carries a concrete allowlist (mixed wildcard +
        # trusted sources still varies by Origin for cache safety).
        if reflection_emitted or cfg["concrete_origins"]:
            tokens.append(ORIGIN_HEADER)
        if kind == "cors_preflight":
            tokens.append(ACRM_HEADER)
            tokens.append(ACRH_HEADER)
    vary = normalize_vary(tokens)
    result["vary"] = vary
    if vary:
        result["headers"]["Vary"] = ", ".join(vary)
    return result


def _deny(kind, reason, origin, cfg):
    return _attach_vary(
        _result(kind, False, 403, reason, origin, {}),
        cfg,
        reflection_emitted=False,
    )


# ---------------------------------------------------------------------------
# Preflight arbitration
# ---------------------------------------------------------------------------


def _parse_request_header_list(raw):
    """Split an ACRH value into validated lower-cased tokens.

    Returns ``(tokens, error_reason)``; exactly one is non-``None``.
    """
    if isinstance(raw, list):
        text = ", ".join(item for item in raw if isinstance(item, str))
    else:
        text = raw
    parts = [part.strip() for part in text.split(",")]
    tokens = []
    for part in parts:
        if not part or not HTTP_TOKEN_RE.match(part):
            return None, "invalid_request_headers"
        tokens.append(part.lower())
    return tokens, None


def _arbitrate_preflight(headers, cfg):
    """Validate ACRM / ACRH.

    Returns ``(error_reason, requested_method, requested_headers)`` where
    ``error_reason`` is ``None`` on success.
    """
    acrm_raw = _raw_header(headers, ACRM_HEADER)
    if not isinstance(acrm_raw, str) or not HTTP_TOKEN_RE.match(acrm_raw):
        return "invalid_request_method", None, []
    requested_method = acrm_raw

    method_allowed = (
        requested_method in SIMPLE_METHODS
        or requested_method in cfg["concrete_methods"]
        or (not cfg["allow_credentials"] and cfg["methods_wildcard"])
    )
    if not method_allowed:
        return "method_not_allowed", requested_method, []

    requested_headers = []
    acrh_raw = _raw_header(headers, ACRH_HEADER)
    if acrh_raw is not None:
        requested_headers, error = _parse_request_header_list(acrh_raw)
        if error is not None:
            return error, requested_method, []
        for header in requested_headers:
            header_allowed = (
                header in PREFLIGHT_SAFELIST_HEADERS
                or header in cfg["concrete_headers_lower"]
                or (
                    not cfg["allow_credentials"]
                    and cfg["headers_wildcard"]
                    and header != "authorization"
                )
            )
            if not header_allowed:
                return "header_not_allowed", requested_method, requested_headers

    return None, requested_method, requested_headers


# ---------------------------------------------------------------------------
# Main evaluation
# ---------------------------------------------------------------------------


def evaluate_cors(policy, request):
    if not isinstance(policy, dict):
        raise CorsError("policy must be an object")
    if not isinstance(request, dict):
        raise CorsError("request must be an object")

    method = request.get("method")
    headers = request.get("headers")
    if not isinstance(method, str) or not HTTP_TOKEN_RE.match(method):
        raise CorsError("request.method must be a non-empty valid HTTP token string")
    _validate_headers_schema(headers if isinstance(headers, dict) else {})
    if not isinstance(headers, dict):
        raise CorsError("request.headers must be a dict")

    cfg = _validate_policy(policy)

    # 1. Missing Origin -> not a CORS request at all.
    raw_origin = _raw_header(headers, ORIGIN_HEADER)
    if raw_origin is None:
        return _result("no_origin", True, 200, None, None, {})

    # 2. Multi-valued Origin is always invalid.
    if isinstance(raw_origin, list):
        return _result("invalid_origin", False, 403, "invalid_origin", None, {})

    parsed_origin = parse_origin(raw_origin)
    if not parsed_origin["valid"]:
        return _result("invalid_origin", False, 403, "invalid_origin", None, {})

    origin = parsed_origin["serialized"]
    is_null_origin = parsed_origin["is_null"]

    # 3. Same-origin fast path against the policy's own origin.
    target_origin = cfg["target_origin"]
    if target_origin is not None:
        target_parsed = parse_origin(target_origin)
        if (
            not target_parsed["is_null"]
            and not parsed_origin["is_null"]
            and target_parsed["tuple"] == parsed_origin["tuple"]
        ):
            return _result("same_origin", True, 200, None, origin, {})

    # 4. Classify the cross-origin request.
    acrm_raw = _raw_header(headers, ACRM_HEADER)
    preflight_shape = (
        method == "OPTIONS"
        and acrm_raw is not None
        and acrm_raw != ""
        and acrm_raw != []
    )
    if preflight_shape:
        kind = "cors_preflight"
    elif is_cors_safelisted_request(method, headers):
        kind = "cors_simple"
    else:
        kind = "cors_actual"

    creds = cfg["allow_credentials"]
    concrete_origins = cfg["concrete_origins"]
    origins_wildcard = cfg["origins_wildcard"]

    # 5. Origin authorization and credential safety boundary.
    reflection_emitted = False
    if creds:
        if is_null_origin:
            return _deny(kind, "credentials_null_origin_forbidden", origin, cfg)
        if origin in concrete_origins:
            acao = origin
            reflection_emitted = True
        elif origins_wildcard:
            return _deny(kind, "credentials_wildcard_forbidden", origin, cfg)
        else:
            return _deny(kind, "origin_not_allowed", origin, cfg)
    else:
        if origin in concrete_origins:
            acao = origin
            reflection_emitted = True
        elif origins_wildcard:
            acao = "*"
        else:
            return _deny(kind, "origin_not_allowed", origin, cfg)

    # 6. Preflight arbitration.
    if kind == "cors_preflight":
        error, requested_method, requested_headers = _arbitrate_preflight(headers, cfg)
        if error is not None:
            return _deny(kind, error, origin, cfg)

        response_headers = {"Access-Control-Allow-Origin": acao}
        if creds:
            response_headers["Access-Control-Allow-Credentials"] = "true"

        if not creds and cfg["methods_wildcard"]:
            response_headers["Access-Control-Allow-Methods"] = "*"
        else:
            methods_out = set(cfg["concrete_methods"])
            # A safelisted requested method is allowed even when absent from
            # the explicit method allowlist and must be advertised.
            if requested_method in SIMPLE_METHODS:
                methods_out.add(requested_method)
            response_headers["Access-Control-Allow-Methods"] = ", ".join(
                sorted(methods_out)
            )

        if not creds and cfg["headers_wildcard"]:
            if "authorization" in cfg["concrete_headers_lower"]:
                response_headers["Access-Control-Allow-Headers"] = "*, authorization"
            else:
                response_headers["Access-Control-Allow-Headers"] = "*"
        else:
            headers_out = set(cfg["concrete_headers_lower"])
            for requested in requested_headers:
                if requested in PREFLIGHT_SAFELIST_HEADERS:
                    headers_out.add(requested)
            if headers_out:
                response_headers["Access-Control-Allow-Headers"] = ", ".join(
                    sorted(headers_out)
                )

        if cfg["max_age"] is not None:
            response_headers["Access-Control-Max-Age"] = str(
                min(cfg["max_age"], cfg["max_age_cap"])
            )

        result = _result(
            kind, True, 204, None, origin, response_headers
        )
        return _attach_vary(result, cfg, reflection_emitted)

    # 7. Actual (simple or non-simple) cross-origin response.
    response_headers = {"Access-Control-Allow-Origin": acao}
    if creds:
        response_headers["Access-Control-Allow-Credentials"] = "true"

    if cfg["exposed_wildcard"] and not creds:
        response_headers["Access-Control-Expose-Headers"] = "*"
    elif cfg["concrete_exposed_lower"]:
        response_headers["Access-Control-Expose-Headers"] = ", ".join(
            cfg["concrete_exposed_lower"]
        )

    result = _result(kind, True, 200, None, origin, response_headers)
    return _attach_vary(result, cfg, reflection_emitted)


# ---------------------------------------------------------------------------
# JSON fixture / CLI envelope
# ---------------------------------------------------------------------------


def evaluate_case(case, default_name="case"):
    """Evaluate a ``strict_cors.json``-style case object.

    Returns the report envelope ``{"name", "valid", "error", "results"}``.
    Schema violations are reported as ``valid: False`` with a message rather
    than raised, so the CLI can exit with status 1.
    """
    if not isinstance(case, dict):
        return {
            "name": default_name,
            "valid": False,
            "error": "case must be an object with an operations list",
            "results": [],
        }

    name = case.get("name")
    if not isinstance(name, str) or not name:
        name = default_name

    try:
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise CorsError("case must be an object with an operations list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise CorsError("each operation must be an object")
            op_type = op.get("op")

            if op_type == "parse_origin":
                raw_origin = op.get("origin")
                if not isinstance(raw_origin, str):
                    raise CorsError("parse_origin.origin must be a string")
                parsed = parse_origin(raw_origin)

                target_origin = op.get("target_origin")
                same_origin = None
                if target_origin is not None:
                    if not isinstance(target_origin, str):
                        raise CorsError(
                            "parse_origin.target_origin must be a string or null"
                        )
                    target_parsed = parse_origin(target_origin)
                    if not target_parsed["valid"]:
                        raise CorsError(
                            "parse_origin.target_origin must be a valid origin"
                        )
                    same_origin = is_same_origin(raw_origin, target_origin)

                results.append(
                    {"op": "parse_origin", **parsed, "same_origin": same_origin}
                )

            elif op_type == "evaluate":
                policy = op.get("policy")
                request = op.get("request")
                if not isinstance(policy, dict):
                    raise CorsError("evaluate.policy must be an object")
                if not isinstance(request, dict):
                    raise CorsError("evaluate.request must be an object")
                outcome = evaluate_cors(policy, request)
                results.append({"op": "evaluate", **outcome})

            else:
                raise CorsError(f"unsupported operation: {op_type!r}")

        return {"name": name, "valid": True, "error": None, "results": results}

    except CorsError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
