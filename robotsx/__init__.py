"""Basic RFC 9309 robots.txt parser and URL checker package."""
from .parser import RobotsError, parse_robots
from .matcher import (
    evaluate_case,
    evaluate_url,
    extract_ua_token,
    normalize_path,
    normalize_pattern,
    pattern_matches,
    percent_normalize,
    select_groups,
)

__all__ = [
    "RobotsError",
    "evaluate_case",
    "evaluate_url",
    "extract_ua_token",
    "normalize_path",
    "normalize_pattern",
    "pattern_matches",
    "percent_normalize",
    "parse_robots",
    "select_groups",
]
