"""Web Linking header parser, RFC 3986 resolver, indexer and serializer."""
from .parser import (
    LinkParseError,
    decode_ext_value,
    encode_ext_value,
    normalize_rel,
    normalize_rel_set,
    parse_raw_links,
)
from .resolver import (
    build_link_index,
    evaluate_case,
    parse_link_headers,
    query_links,
    resolve_uri,
    serialize_links,
)

__all__ = [
    "LinkParseError",
    "build_link_index",
    "decode_ext_value",
    "encode_ext_value",
    "evaluate_case",
    "normalize_rel",
    "normalize_rel_set",
    "parse_link_headers",
    "parse_raw_links",
    "query_links",
    "resolve_uri",
    "serialize_links",
]
