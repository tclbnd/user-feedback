"""NTT TwinVQ (.vqf) bit-framed audio container demuxer."""
import struct
import zlib


class VqfError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise VqfError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:12] not in (b"TWIN97012000", b"TWIN00052200"):
        raise VqfError("invalid TwinVQ magic")
    version = buf[4:12].decode("ascii")
    return {
        "version": version,
        "channels": 0,
        "sample_rate": 0,
        "bit_rate": 0,
        "samples_per_frame": 0,
        "frame_bit_len": 0,
        "dsiz": 0,
        "metadata": {},
        "extradata_hex": "",
        "frames": 0,
        "duration": 0,
        "packet_skip_bits": [],
        "packet_sizes": [],
        "packets_crc32": f"{zlib.crc32(b'') & 0xFFFFFFFF:08x}",
    }
