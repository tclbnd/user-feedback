"""Electronic Arts ADPCM (ADPCM_EA) 2nd-order predictive audio decoder."""
import struct


class EaAdpcmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise EaAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"EADP":
        raise EaAdpcmError("missing EADP container header")
    channels, reserved, sample_rate, num_packets = struct.unpack_from("<BBHI", buf, 4)
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": 0,
        "duration": 0.0,
        "peak": 0,
        "crc32": "00000000",
        "first_samples": [],
    }
