"""macekit: Apple MACE 3:1 / 6:1 audio decoder."""
from .mace import (
    MAGIC,
    Channel,
    MaceError,
    decode_packet,
    parse,
)

__all__ = ["MAGIC", "Channel", "MaceError", "decode_packet", "parse"]
