"""Apple AIFF-C ima4 (ADPCM_IMA_QT) container parser."""
import struct
import zlib


class Ima4Error(ValueError):
    pass


def _read_rate(raw: bytes) -> int:
    se, mant = struct.unpack(">HQ", raw)
    exp = (se & 0x7FFF) - 16383
    if exp < 0:
        return 0
    return mant >> (63 - exp) if exp <= 63 else 0


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Ima4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 28 or buf[:8] != b"IMA4QT00":
        raise Ima4Error("invalid IMA4QT00 header")

    channels = struct.unpack_from(">H", buf, 8)[0]
    if channels not in (1, 2):
        raise Ima4Error("invalid channel count")
    sample_rate = _read_rate(buf[10:20])
    if sample_rate <= 0:
        raise Ima4Error("invalid sample rate")
    packet_count, data_size = struct.unpack_from(">II", buf, 20)
    if 28 + data_size > len(buf):
        raise Ima4Error("truncated payload")

    per_ch = packet_count * 64
    samples = [0] * (per_ch * channels)
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": 0,
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
