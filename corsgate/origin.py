"""Strict Fetch Standard / URL-compatible ``Origin`` parsing and normalization.

The parser accepts exactly two forms::

    "null"
    scheme://host[:port]

where ``host`` is an ASCII DNS name, a strict dotted-quad IPv4 literal, or a
bracketed IPv6 literal.  Everything else (whitespace, control characters,
userinfo, paths, queries, fragments, malformed ports, ...) yields
``valid: False`` instead of raising.  Schema-level type errors (non-string
input) raise :class:`CorsError`.
"""

import ipaddress
import re

__all__ = [
    "CorsError",
    "DEFAULT_PORTS",
    "HTTP_TOKEN_RE",
    "canonical_header_name",
    "is_same_origin",
    "normalize_vary",
    "parse_origin",
]


class CorsError(ValueError):
    """Raised on invalid CORS policy or case schemas."""


# RFC 7230 token characters: ! # $ % & ' * + - . ^ _ ` | ~ and DIGIT/ALPHA
HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_IPV4_QUAD_RE = re.compile(r"^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$")

# Default ports that are omitted from the serialized origin and represented
# as ``tuple.port is None``.
DEFAULT_PORTS = {
    "http": 80,
    "https": 443,
    "ws": 80,
    "wss": 443,
}

_PRIORITY_VARY = (
    "Origin",
    "Access-Control-Request-Method",
    "Access-Control-Request-Headers",
)


def _invalid_result():
    return {"valid": False, "is_null": False, "serialized": None, "tuple": None}


def _parse_port(text):
    """Validate a port component.

    Returns the integer port in ``1..65535`` or ``None`` when malformed
    (empty, non-digits, leading zero, out of range).
    """
    if not text or not all("0" <= ch <= "9" for ch in text):
        return None
    if len(text) > 1 and text[0] == "0":
        return None
    port = int(text)
    if not 1 <= port <= 65535:
        return None
    return port


def _normalize_dns_or_ipv4(host):
    """Return the canonical host string (lower-cased) or ``None`` if invalid."""
    lowered = host.lower()

    quad = _IPV4_QUAD_RE.match(lowered)
    if quad is not None:
        octets = []
        for group in quad.groups():
            if len(group) > 1 and group[0] == "0":
                return None  # leading zeros are forbidden in strict IPv4
            value = int(group)
            if value > 255:
                return None
            octets.append(str(value))
        return ".".join(octets)

    labels = lowered.split(".")
    for label in labels:
        if not _DNS_LABEL_RE.match(label):
            return None
    return lowered


def _normalize_ipv6(text):
    """Validate and canonicalize a bracketed IPv6 literal body.

    Returns the RFC 5952 compressed, lower-cased, bracketed form
    (e.g. ``[2001:db8::1]``) or ``None``.
    """
    if not text or "%" in text:
        # Empty literal or zone identifier (not part of an Origin triple).
        return None
    try:
        address = ipaddress.IPv6Address(text)
    except ValueError:
        return None
    return "[" + address.compressed + "]"


def parse_origin(raw):
    """Parse and normalize an ``Origin`` header value.

    Returns a dict with keys ``valid``, ``is_null``, ``serialized`` and
    ``tuple``.  For valid non-null origins ``tuple`` is
    ``{"scheme": ..., "host": ..., "port": ...}`` where a default port is
    normalized to ``None`` and IPv6 hosts stay bracketed in canonical form.
    """
    if not isinstance(raw, str):
        raise CorsError("origin must be a string")

    if raw == "null":
        return {"valid": True, "is_null": True, "serialized": "null", "tuple": None}

    # Strict character envelope: printable ASCII only, no whitespace or
    # control characters (this rejects surrounding whitespace as well).
    for ch in raw:
        code = ord(ch)
        if code < 0x21 or code == 0x7F or code > 0x7E:
            return _invalid_result()

    if "://" not in raw:
        return _invalid_result()

    scheme, authority = raw.split("://", 1)
    if not _SCHEME_RE.match(scheme):
        return _invalid_result()
    scheme = scheme.lower()

    # The authority must be a bare host[:port]; any of these delimiters
    # introduces userinfo, a path, a query or a fragment.
    if any(ch in authority for ch in "/?#@"):
        return _invalid_result()

    port = None

    if authority.startswith("["):
        bracket_end = authority.find("]")
        if bracket_end == -1 or authority.find("[", 1) != -1:
            return _invalid_result()
        ipv6_body = authority[1:bracket_end]
        tail = authority[bracket_end + 1 :]
        if tail == "":
            pass
        elif tail.startswith(":"):
            port = _parse_port(tail[1:])
            if port is None:
                return _invalid_result()
        else:
            return _invalid_result()
        host = _normalize_ipv6(ipv6_body)
        if host is None:
            return _invalid_result()
    else:
        host_text = authority
        if ":" in authority:
            host_part, port_text = authority.rsplit(":", 1)
            if ":" in host_part:
                # Unbracketed IPv6-ish authority is ambiguous and invalid.
                return _invalid_result()
            port = _parse_port(port_text)
            if port is None:
                return _invalid_result()
            host_text = host_part
        host = _normalize_dns_or_ipv4(host_text)
        if host is None:
            return _invalid_result()

    if port is not None and DEFAULT_PORTS.get(scheme) == port:
        port = None

    serialized = f"{scheme}://{host}"
    if port is not None:
        serialized += f":{port}"

    return {
        "valid": True,
        "is_null": False,
        "serialized": serialized,
        "tuple": {"scheme": scheme, "host": host, "port": port},
    }


def is_same_origin(origin_a, origin_b):
    """Return whether two serialized origins share the normalized triple.

    Two ``"null"`` origins are never same-origin.  Invalid inputs are never
    same-origin.
    """
    try:
        parsed_a = parse_origin(origin_a)
        parsed_b = parse_origin(origin_b)
    except CorsError:
        return False
    if not parsed_a["valid"] or not parsed_b["valid"]:
        return False
    if parsed_a["is_null"] or parsed_b["is_null"]:
        return False
    return parsed_a["tuple"] == parsed_b["tuple"]


def canonical_header_name(token):
    """Normalize a header token to standard Title-Case (``accept-encoding``
    -> ``Accept-Encoding``)."""
    return "-".join(
        segment[:1].upper() + segment[1:].lower()
        for segment in token.strip().lower().split("-")
    )


def normalize_vary(tokens):
    """Deduplicate, canonicalize and order ``Vary`` tokens.

    A literal ``"*"`` collapses the whole list to ``["*"]``.  Otherwise the
    three CORS request-discriminator tokens come first in fixed order,
    followed by the remaining tokens sorted by lowercase name.
    """
    cleaned = [token.strip() for token in tokens if isinstance(token, str) and token.strip()]
    if any(token.lower() == "*" for token in cleaned):
        return ["*"]

    canonical_by_key = {}
    for token in cleaned:
        key = token.lower()
        if key not in canonical_by_key:
            canonical_by_key[key] = canonical_header_name(token)

    canonical = list(canonical_by_key.values())
    priority_set = set(_PRIORITY_VARY)
    head = [name for name in _PRIORITY_VARY if name in canonical]
    rest = sorted(
        (name for name in canonical if name not in priority_set),
        key=lambda name: name.lower(),
    )
    return head + rest
