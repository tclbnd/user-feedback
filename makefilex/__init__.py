"""GNU Make subset parser, variable expander, and incremental build planner."""

from .errors import MakefileError
from .parser import parse_makefile
from .planner import plan_build, run_operations

__all__ = [
    "plan_build",
    "run_operations",
    "parse_makefile",
    "MakefileError",
]
