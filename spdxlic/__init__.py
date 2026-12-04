"""SPDX v2.3 license expression parser, normalizer, and policy solver."""

from .engine import (
    DEFAULT_EXCEPTIONS,
    DEFAULT_LICENSES,
    SYNTAX_ERROR,
    UNKNOWN_EXCEPTION,
    UNKNOWN_LICENSE,
    And,
    License,
    Or,
    SpdxEngine,
    SpdxExpressionError,
    With,
    iter_atoms,
    normalize_ast,
    render,
    run_scenario,
)

__all__ = [
    "SpdxEngine",
    "SpdxExpressionError",
    "DEFAULT_LICENSES",
    "DEFAULT_EXCEPTIONS",
    "SYNTAX_ERROR",
    "UNKNOWN_LICENSE",
    "UNKNOWN_EXCEPTION",
    "License",
    "With",
    "And",
    "Or",
    "normalize_ast",
    "render",
    "iter_atoms",
    "run_scenario",
]
