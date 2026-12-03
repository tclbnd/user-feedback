"""corsgate: zero-dependency Fetch Standard CORS policy engine."""
from .origin import (
    CorsError,
    canonical_header_name,
    is_same_origin,
    normalize_vary,
    parse_origin,
)
from .policy import evaluate_case, evaluate_cors, is_cors_safelisted_request

__all__ = [
    "CorsError",
    "canonical_header_name",
    "evaluate_case",
    "evaluate_cors",
    "is_cors_safelisted_request",
    "is_same_origin",
    "normalize_vary",
    "parse_origin",
]
