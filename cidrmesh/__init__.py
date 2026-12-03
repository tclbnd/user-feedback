"""Basic dual-stack CIDR parser and routing table prototype."""
from .addr import CidrMeshError, format_address, parse_address, parse_cidr
from .routing import evaluate_case, exclude_cidrs, lookup_routes, summarize_cidrs

__all__ = [
    "CidrMeshError",
    "evaluate_case",
    "exclude_cidrs",
    "format_address",
    "lookup_routes",
    "parse_address",
    "parse_cidr",
    "summarize_cidrs",
]
