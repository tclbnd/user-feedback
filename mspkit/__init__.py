"""mspkit: decoder and validator for legacy Microsoft Paint (``.msp``) files."""

from .msp import (
    HEADER_SIZE,
    MAGIC_V1,
    MAGIC_V2,
    MspError,
    parse,
)

__all__ = ["HEADER_SIZE", "MAGIC_V1", "MAGIC_V2", "MspError", "parse"]
