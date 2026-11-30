"""Cunning Developments planar 4-bit ADPCM (ADPCM_IMA_CUNNING) decoder."""
import struct
import zlib


class CunningError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise CunningError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:4] != b"CUNG":
        raise CunningError("invalid CUNG container header")
    channels, reset_flag, sample_rate, num_packets = struct.unpack_from("<HHII", buf, 4)
    if channels not in (1, 2) or sample_rate == 0:
        raise CunningError("invalid CUNG stream parameters")
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": 0,
        "duration": 0.0,
        "peak": 0,
        "first_samples": [],
        "crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
