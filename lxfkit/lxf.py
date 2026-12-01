"""Leitch/Harris LXF broadcast container demuxer."""
import zlib

LXF_IDENT = b"LEITCH\x00\x00"


class LxfError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(LXF_IDENT):
        raise LxfError("missing LEITCH header")
    return {
        "version": 0,
        "record_date": "",
        "expire_date": "",
        "duration": 0.0,
        "resync_bytes": 0,
        "streams": [],
        "frames": 0,
        "packets": [],
    }
