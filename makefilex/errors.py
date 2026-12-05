"""Error codes and exception type for the makefilex planner.

The codes mirror the contract documented in ``README.md``:

``SYNTAX_ERROR``, ``ORPHAN_RECIPE``, ``UNCLOSED_VAR_REF``,
``RECURSIVE_VAR_LOOP``, ``CYCLIC_DEPENDENCY``, ``MISSING_DEPENDENCY`` and
``UNKNOWN_TARGET``.
"""

from __future__ import annotations


SYNTAX_ERROR = "SYNTAX_ERROR"
ORPHAN_RECIPE = "ORPHAN_RECIPE"
UNCLOSED_VAR_REF = "UNCLOSED_VAR_REF"
RECURSIVE_VAR_LOOP = "RECURSIVE_VAR_LOOP"
CYCLIC_DEPENDENCY = "CYCLIC_DEPENDENCY"
MISSING_DEPENDENCY = "MISSING_DEPENDENCY"
UNKNOWN_TARGET = "UNKNOWN_TARGET"


class MakefileError(Exception):
    """A planning/parsing failure carrying one of the documented error codes."""

    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message

    def to_result_error(self) -> dict:
        return {
            "op": "plan",
            "ok": False,
            "error_code": self.error_code,
            "variables": {},
            "up_to_date": False,
            "steps": [],
        }
