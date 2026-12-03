"""Basic Fetch Standard CORS policy prototype."""
from .origin import CorsError, is_same_origin, parse_origin
from .policy import evaluate_case, evaluate_cors, is_cors_safelisted_request

__all__ = [
    "CorsError",
    "evaluate_case",
    "evaluate_cors",
    "is_cors_safelisted_request",
    "is_same_origin",
    "parse_origin",
]
