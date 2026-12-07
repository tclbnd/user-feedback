"""evalrater: inter-rater agreement audit with Krippendorff's alpha, Fleiss' kappa and Dawid-Skene."""
from .engine import EvalRaterError, evaluate_case

__all__ = ["EvalRaterError", "evaluate_case"]
