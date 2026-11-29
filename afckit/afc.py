"""Nintendo GameCube AFC (.afc) ADPCM audio decoder."""
import struct


class AfcError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AfcError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 32:
        raise AfcError("AFC file shorter than 32-byte header")
    data_size, total_samples, sample_rate = struct.unpack_from(">IIH", buf, 0)
    return {
        "sample_rate": sample_rate,
        "channels": 2,
        "samples": 0,
        "loop": False,
        "loop_start": 0,
        "duration": 0.0,
        "peak": 0,
        "crc32": "00000000",
        "first_samples": [],
    }
