"""Atomic Agent state transaction engine (RFC 6901 / RFC 6902 / RFC 7396)."""
from .engine import (
    PatchError,
    apply_json_patch,
    apply_merge_patch,
    evaluate_case,
    json_equal,
    parse_json_pointer,
    state_fingerprint,
)

__all__ = [
    "PatchError",
    "apply_json_patch",
    "apply_merge_patch",
    "evaluate_case",
    "json_equal",
    "parse_json_pointer",
    "state_fingerprint",
]
