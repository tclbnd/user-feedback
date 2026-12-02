"""Basic RFC 9110 HTTP content negotiation and Range arbitration prototype."""
from .negotiate import (
    NegotiationError, negotiate_representation, parse_accept,
    parse_accept_encoding, parse_accept_language, parse_qvalue,
)
from .ranges import (
    evaluate_case, evaluate_if_range, evaluate_range, evaluate_request,
    parse_etag, parse_http_date, parse_range_header,
)

__all__ = [
    "NegotiationError", "evaluate_case", "evaluate_if_range", "evaluate_range",
    "evaluate_request", "negotiate_representation", "parse_accept",
    "parse_accept_encoding", "parse_accept_language", "parse_etag",
    "parse_http_date", "parse_qvalue", "parse_range_header",
]
