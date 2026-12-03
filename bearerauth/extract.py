"""RFC 6750 / RFC 8707 Bearer token extraction and challenge generation.

Implements the three extraction channels of RFC 6750 (Authorization header,
form-encoded body parameter, URI query parameter), strict ``b64token``
grammar, channel mutual-exclusion arbitration, schema/policy validation and
the ``WWW-Authenticate`` challenge formatter with RFC 9110 quoted-string
escaping.
"""
import re
from urllib.parse import parse_qsl


class BearerConfigError(ValueError):
    """Raised on invalid input cases or configurations."""


# RFC 6750 §2.1 b64token: 1*( ALPHA / DIGIT / "-" / "." / "_" / "~" /
# "+" / "/" ) *"=".  The character class intentionally excludes '=' from
# the leading run so padding may only appear at the very end.
_B64TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/-]+=*\Z")

# RFC 6749 §3.3 scope-token = 1*( %x21 / %x23-5B / %x5D-7E )
_SCOPE_TOKEN_RE = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+\Z")

# RFC 7230 §3.1.1 method / token characters.
_METHOD_TOKEN_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+\Z")
_SCHEME_WORD_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")

# Strict Bearer credential grammar: scheme (case-insensitive) followed by
# one or more ASCII SP (0x20 -- explicitly NOT HTAB) and the credential
# remainder, which is then checked against the b64token grammar.
_BEARER_HEADER_RE = re.compile(r"^(?i:bearer)( +)(.*)\Z")

_FORM_MEDIA_TYPE = "application/x-www-form-urlencoded"


def is_valid_b64token(text):
    """Return True iff *text* is a non-empty RFC 6750 b64token."""
    return isinstance(text, str) and _B64TOKEN_RE.fullmatch(text) is not None


def escape_quoted_string(value):
    """Escape a value for use inside an HTTP quoted-string (RFC 9110)."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def build_www_authenticate(realm, error=None, error_description=None,
                           scopes=None, *, scope=None):
    """Build a ``WWW-Authenticate: Bearer ...`` challenge header value.

    All quoted parameter values have ``\\`` and ``"`` escaped.  The scope
    parameter may be supplied as ``scope`` (a ready space-joined string) or
    via the legacy ``scopes`` argument (a string or an iterable of strings).
    """
    parts = [f'realm="{escape_quoted_string(realm)}"']
    if error is not None:
        parts.append(f'error="{escape_quoted_string(error)}"')
    if error_description is not None:
        parts.append(
            f'error_description="{escape_quoted_string(error_description)}"'
        )
    scope_value = scope
    if scope_value is None and scopes is not None:
        if isinstance(scopes, str):
            scope_value = scopes
        else:
            scope_value = " ".join(str(item) for item in scopes)
    if scope_value is not None and scope_value != "":
        parts.append(f'scope="{escape_quoted_string(scope_value)}"')
    return "Bearer " + ", ".join(parts)


def _strict_int(value, name, *, minimum=None):
    # bool is a subclass of int but is never accepted as an integer policy.
    if isinstance(value, bool) or not isinstance(value, int):
        raise BearerConfigError(f"policy.{name} must be an integer")
    if minimum is not None and value < minimum:
        raise BearerConfigError(f"policy.{name} must be >= {minimum}")
    return value


def normalize_policy(policy):
    """Validate *policy* and return a dict with every documented default."""
    if policy is None:
        raw = {}
    elif isinstance(policy, dict):
        raw = policy
    else:
        raise BearerConfigError("policy must be an object")

    realm = raw.get("realm", "api")
    if not isinstance(realm, str):
        raise BearerConfigError("policy.realm must be a string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in realm):
        raise BearerConfigError(
            "policy.realm must not contain ASCII control characters (< 0x20 or 0x7f)"
        )

    allow_form = raw.get("allow_form", True)
    if not isinstance(allow_form, bool):
        raise BearerConfigError("policy.allow_form must be a boolean")

    allow_query = raw.get("allow_query", True)
    if not isinstance(allow_query, bool):
        raise BearerConfigError("policy.allow_query must be a boolean")

    resource = raw.get("resource", None)
    if resource is not None and not isinstance(resource, str):
        raise BearerConfigError("policy.resource must be a string or null")

    required_scopes = raw.get("required_scopes", [])
    if (not isinstance(required_scopes, list)
            or not all(isinstance(item, str)
                       and _SCOPE_TOKEN_RE.fullmatch(item)
                       for item in required_scopes)):
        raise BearerConfigError(
            "policy.required_scopes must be a list of RFC 6749 scope-tokens"
        )

    mode = raw.get("scope_challenge_mode", "required")
    if mode not in ("required", "missing"):
        raise BearerConfigError(
            "policy.scope_challenge_mode must be 'required' or 'missing'"
        )

    now = _strict_int(raw.get("now", 0), "now")
    clock_skew = _strict_int(raw.get("clock_skew", 0), "clock_skew", minimum=0)

    hmac_secret = raw.get("hmac_secret", None)
    if hmac_secret is not None and not isinstance(hmac_secret, str):
        raise BearerConfigError("policy.hmac_secret must be a string or null")

    revoked_tokens = raw.get("revoked_tokens", [])
    if (not isinstance(revoked_tokens, list)
            or not all(isinstance(item, str) for item in revoked_tokens)):
        raise BearerConfigError("policy.revoked_tokens must be a list of strings")

    revoked_jtis = raw.get("revoked_jtis", [])
    if (not isinstance(revoked_jtis, list)
            or not all(isinstance(item, str) for item in revoked_jtis)):
        raise BearerConfigError("policy.revoked_jtis must be a list of strings")

    return {
        "realm": realm,
        "allow_form": allow_form,
        "allow_query": allow_query,
        "resource": resource,
        "required_scopes": list(required_scopes),
        "scope_challenge_mode": mode,
        "now": now,
        "clock_skew": clock_skew,
        "hmac_secret": hmac_secret,
        "revoked_tokens": list(revoked_tokens),
        "revoked_jtis": list(revoked_jtis),
    }


def validate_request(request):
    """Validate the request envelope; raise BearerConfigError on bad schemas."""
    if not isinstance(request, dict):
        raise BearerConfigError("request must be an object with headers")
    headers = request.get("headers", {})
    if not isinstance(headers, dict):
        raise BearerConfigError("request.headers must be an object")

    seen_lower = set()
    for key, value in headers.items():
        if not isinstance(key, str):
            raise BearerConfigError("header names must be strings")
        lower_key = key.lower()
        if lower_key in seen_lower:
            raise BearerConfigError(
                f"duplicate header name differing only by case: {key!r}"
            )
        seen_lower.add(lower_key)
        if isinstance(value, str):
            continue
        if isinstance(value, list):
            if not all(isinstance(item, str) for item in value):
                raise BearerConfigError(
                    f"header {key!r} values must all be strings"
                )
        else:
            raise BearerConfigError(
                f"header {key!r} value must be a string or a list of strings"
            )

    method = request.get("method")
    if method is not None:
        if not isinstance(method, str) or not method:
            raise BearerConfigError("request.method must be a non-empty string")
        if _METHOD_TOKEN_RE.fullmatch(method) is None:
            raise BearerConfigError("request.method must be an HTTP method token")

    body = request.get("body", "")
    if body is not None and not isinstance(body, str):
        raise BearerConfigError("request.body must be a string")
    query = request.get("query", "")
    if query is not None and not isinstance(query, str):
        raise BearerConfigError("request.query must be a string")
    return request


def validate_token_store(token_store):
    """Validate the optional token_store envelope."""
    if token_store is None:
        return {}
    if not isinstance(token_store, dict):
        raise BearerConfigError("token_store must be an object")
    for token, record in token_store.items():
        if not isinstance(token, str):
            raise BearerConfigError("token_store keys must be token strings")
        if not isinstance(record, dict):
            raise BearerConfigError(f"token_store[{token!r}] must be an object")
    return token_store


def _header_values(headers, target):
    """Return every string value of the case-insensitive header *target*."""
    wanted = target.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == wanted:
            if isinstance(value, str):
                return [value]
            return list(value)
    return []


def _credential_result(source, token):
    return {
        "ok": True,
        "status": 200,
        "error": None,
        "reason": "ok",
        "source": source,
        "token": token,
        "www_authenticate": None,
    }


def _failure_result(status, error, reason, source, realm):
    challenge = (
        build_www_authenticate(realm, error=error)
        if error is not None
        else build_www_authenticate(realm)
    )
    return {
        "ok": False,
        "status": status,
        "error": error,
        "reason": reason,
        "source": source,
        "token": None,
        "www_authenticate": challenge,
    }


def _analyze_authorization_header(headers, realm):
    """Analyze channel 1 (RFC 6750 §2.1).

    Returns a channel result dict (credential or failure) or ``None`` when
    the channel carries no Bearer credential at all.
    """
    bearer_values = []
    for raw in _header_values(headers, "Authorization"):
        match = _BEARER_HEADER_RE.match(raw)
        if match is not None:
            candidate = match.group(2)
            if is_valid_b64token(candidate):
                bearer_values.append(("valid", candidate))
            else:
                bearer_values.append(("malformed", None))
            continue
        scheme_match = _SCHEME_WORD_RE.match(raw)
        scheme = scheme_match.group(0).lower() if scheme_match else ""
        if scheme == "bearer":
            # Bearer scheme present but the strict SP/token grammar failed
            # (e.g. HTAB separator, empty or whitespace-laden credential).
            bearer_values.append(("malformed", None))
        # Any other scheme (Basic, DPoP, ...) is ignored by this channel.

    if len(bearer_values) >= 2:
        return _failure_result(
            400, "invalid_request", "multiple_bearer_headers", "header", realm
        )
    if len(bearer_values) == 1:
        state, token = bearer_values[0]
        if state == "malformed":
            return _failure_result(
                400, "invalid_request", "malformed_bearer_header", "header", realm
            )
        return _credential_result("header", token)
    return None


def _content_type_media_type(headers):
    values = _header_values(headers, "Content-Type")
    if not values:
        return None
    # Media type is the part before the first ';'; parameters are ignored
    # and the media type itself is case-insensitive.
    return values[0].split(";", 1)[0].strip().lower()


def _analyze_form_body(request, pol):
    """Analyze channel 2 (RFC 6750 §2.2)."""
    body = request.get("body", "") or ""
    if not body:
        return None
    if _content_type_media_type(request.get("headers", {})) != _FORM_MEDIA_TYPE:
        # The form channel is only inspected for form-urlencoded bodies.
        return None

    pairs = parse_qsl(body, keep_blank_values=True)
    values = [value for key, value in pairs if key == "access_token"]
    if not values:
        return None

    realm = pol["realm"]
    method = (request.get("method") or "").strip().upper()
    if method in ("GET", "HEAD"):
        return _failure_result(
            400, "invalid_request", "form_method_not_allowed", "form", realm
        )
    if not pol["allow_form"]:
        return _failure_result(
            400, "invalid_request", "form_transport_disabled", "form", realm
        )
    if len(values) >= 2:
        return _failure_result(
            400, "invalid_request", "duplicate_form_token", "form", realm
        )
    token = values[0]
    if not is_valid_b64token(token):
        return _failure_result(
            400, "invalid_request", "malformed_form_token", "form", realm
        )
    return _credential_result("form", token)


def _analyze_query(request, pol):
    """Analyze channel 3 (RFC 6750 §2.3)."""
    query = request.get("query", "") or ""
    if query.startswith("?"):
        query = query[1:]
    if not query:
        return None

    pairs = parse_qsl(query, keep_blank_values=True)
    values = [value for key, value in pairs if key == "access_token"]
    if not values:
        return None

    realm = pol["realm"]
    if not pol["allow_query"]:
        return _failure_result(
            400, "invalid_request", "query_transport_disabled", "query", realm
        )
    if len(values) >= 2:
        return _failure_result(
            400, "invalid_request", "duplicate_query_token", "query", realm
        )
    token = values[0]
    if not is_valid_b64token(token):
        return _failure_result(
            400, "invalid_request", "malformed_query_token", "query", realm
        )
    return _credential_result("query", token)


def extract_bearer_token(request, policy=None):
    """Extract and arbitrate a Bearer token from *request*.

    Returns a result dict with ``ok``/``status``/``error``/``reason``/
    ``source``/``token``/``www_authenticate``.  Configuration/schema
    problems raise :class:`BearerConfigError`.
    """
    validate_request(request)
    pol = normalize_policy(policy)
    realm = pol["realm"]
    headers = request.get("headers", {})

    header_channel = _analyze_authorization_header(headers, realm)
    form_channel = _analyze_form_body(request, pol)
    query_channel = _analyze_query(request, pol)

    # Channel-local grammar/policy failures are decisive.
    for channel in (header_channel, form_channel, query_channel):
        if channel is not None and not channel["ok"]:
            return channel

    credentials = [
        channel
        for channel in (header_channel, form_channel, query_channel)
        if channel is not None and channel["ok"]
    ]

    # Strict mutual exclusion: more than one supplying channel is an error
    # even when the credential values are identical (RFC 6750 §2, §3.1).
    if len(credentials) > 1:
        return _failure_result(
            400, "invalid_request", "multiple_methods", "multiple", realm
        )
    if len(credentials) == 1:
        return credentials[0]

    # No credentials at all: 401 with a bare realm challenge and NO error
    # parameter (RFC 6750 §3.1).
    return _failure_result(
        401, None, "missing_credentials", None, realm
    )

