"""Basic DNS wire-format parser prototype."""
from .name import DnsWireError, canonical_name_wire, canonicalize_name, decode_name
from .packet import TYPE_NAMES, canonicalize_rrset, evaluate_case, parse_packet

__all__ = [
    "DnsWireError",
    "TYPE_NAMES",
    "canonical_name_wire",
    "canonicalize_name",
    "canonicalize_rrset",
    "decode_name",
    "evaluate_case",
    "parse_packet",
]
