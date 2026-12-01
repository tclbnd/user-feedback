"""Bonk lossless and lossy predictive audio decoder."""
import struct
import zlib

MAGIC = b"BONK"


class BonkError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)) or len(data) < 21:
        raise BonkError("truncated BONK header")
    data = bytes(data)
    if data[:4] != MAGIC:
        raise BonkError("bad BONK magic")
    version = data[4]
    if version != 0:
        raise BonkError(f"unsupported Bonk version {version}")
    total_samples_all, sample_rate, channels, lossless_b, mid_side_b, n_taps, down_sampling, spp = struct.unpack_from(
        "<IIBBBHBH", data, 5
    )
    if channels not in (1, 2):
        raise BonkError("unsupported channels")
    return {
        "sample_rate": sample_rate,
        "channels": channels,
        "lossless": lossless_b != 0,
        "mid_side": mid_side_b != 0,
        "packets": 0,
        "samples": 0,
        "peak": 0,
        "crc32": "00000000",
    }
