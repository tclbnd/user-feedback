"""Basic HTTP Digest authentication prototype."""
from .engine import DigestAuthServer, compute_digest, compute_ha1, evaluate_case
from .header import (
    DigestError,
    decode_ext_value,
    format_authentication_info,
    format_www_authenticate,
    normalize_uri,
    parse_auth_header,
    uri_in_domain,
    uris_equivalent,
)

__all__ = [
    "DigestAuthServer",
    "DigestError",
    "compute_digest",
    "compute_ha1",
    "decode_ext_value",
    "evaluate_case",
    "format_authentication_info",
    "format_www_authenticate",
    "normalize_uri",
    "parse_auth_header",
    "uri_in_domain",
    "uris_equivalent",
]
