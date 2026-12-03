"""semverx: strict SemVer 2.0.0 parsing, range evaluation and dependency solving."""
from .version import (
    CompiledRange,
    SemverError,
    compare_versions,
    parse_range,
    parse_version,
    precedence_key,
    satisfies,
    select_versions,
)
from .solver import evaluate_case, resolve_dependencies

__all__ = [
    "CompiledRange",
    "SemverError",
    "compare_versions",
    "evaluate_case",
    "parse_range",
    "parse_version",
    "precedence_key",
    "resolve_dependencies",
    "satisfies",
    "select_versions",
]
