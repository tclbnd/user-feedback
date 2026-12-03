"""Basic RFC 5322 / RFC 2047 email header and address prototype."""
from .address import evaluate_case, parse_addresses, route_message
from .headers import MailHeaderError, decode_encoded_words, unfold_headers

__all__ = [
    "MailHeaderError",
    "decode_encoded_words",
    "evaluate_case",
    "parse_addresses",
    "route_message",
    "unfold_headers",
]
