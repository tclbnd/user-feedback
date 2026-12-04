"""Basic RFC 9309 robots.txt parser and URL checker prototype."""
from .parser import RobotsError, parse_robots
from .matcher import (
    evaluate_case,
    evaluate_url,
    extract_ua_token,
    normalize_path,
    normalize_pattern,
    pattern_matches,
    select_groups,
)

__all__ = [
    "RobotsError",
    "evaluate_case",
    "evaluate_url",
    "extract_ua_token",
    "normalize_path",
    "normalize_pattern",
    "parse_robots",
    "pattern_matches",
    "select_groups",
]
