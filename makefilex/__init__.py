"""GNU Make subset parser, variable expander, and incremental build planner."""

from .planner import plan_build, run_operations

__all__ = ["plan_build", "run_operations"]
