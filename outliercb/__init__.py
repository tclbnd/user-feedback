"""outliercb package."""
from .detector import DEFAULTS, Detector, OutlierError, evaluate_case, load_config

__all__ = ["DEFAULTS", "Detector", "OutlierError", "evaluate_case", "load_config"]
