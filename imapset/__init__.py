"""imapset package."""
from .imap import (
    ImapSetError,
    evaluate_case,
    evaluate_search,
    expand_sequence_set,
    parse_search_query,
    parse_sequence_set,
)

__all__ = [
    "ImapSetError",
    "parse_sequence_set",
    "expand_sequence_set",
    "parse_search_query",
    "evaluate_search",
    "evaluate_case",
]
