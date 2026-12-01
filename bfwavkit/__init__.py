"""bfwavkit: NintendoWare FWAV (.bfwav) container demuxer and PCM8/PCM16 decoder."""

from .bfwav import BfwavError, parse

__all__ = ["BfwavError", "parse"]
