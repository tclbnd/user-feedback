"""Basic SemVer parsing and greedy dependency resolution prototype."""
from .version import SemverError, compare_versions, parse_range, parse_version, satisfies
from .solver import evaluate_case, resolve_dependencies, select_versions

__all__ = [
    "SemverError",
    "compare_versions",
    "evaluate_case",
    "parse_range",
    "parse_version",
    "resolve_dependencies",
    "satisfies",
    "select_versions",
]
