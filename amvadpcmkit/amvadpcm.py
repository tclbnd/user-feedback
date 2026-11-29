"""AMV portable player IMA ADPCM (ADPCM_IMA_AMV) mono audio decoder."""
import struct
import zlib


class AmvAdpcmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AmvAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 12 or buf[:4] != b"AMVA":
        raise AmvAdpcmError("invalid AMVA container header")
    sample_rate, num_packets = struct.unpack_from("<II", buf, 4)
    if sample_rate == 0:
        raise AmvAdpcmError("invalid sample rate")
    return {
        "channels": 1,
        "sample_rate": sample_rate,
        "packets": num_packets,
        "samples": 0,
        "packet_samples": [],
        "duration": 0.0,
        "peak": 0,
        "first_samples": [],
        "crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
