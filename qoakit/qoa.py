"""Quite OK Audio (.qoa) container parser and baseline slice reader."""
import struct
import zlib


class QoaError(ValueError):
    pass


RAW_RESIDUAL = (1, -1, 3, -3, 5, -5, 7, -7)


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise QoaError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:4] != b"qoaf":
        raise QoaError("invalid QOA file header")

    total_samples = struct.unpack_from(">I", buf, 4)[0]
    if total_samples == 0:
        raise QoaError("QOA total_samples must be positive")

    hdr = struct.unpack_from(">Q", buf, 8)[0]
    channels = (hdr >> 56) & 0xFF
    sample_rate = (hdr >> 32) & 0xFFFFFF
    fsamples = (hdr >> 16) & 0xFFFF
    fsize = hdr & 0xFFFF
    if channels == 0 or sample_rate == 0 or fsamples == 0:
        raise QoaError("invalid QOA frame header")

    num_slices = (fsamples + 19) // 20
    pos = 16 + channels * 16
    if pos + num_slices * channels * 8 > len(buf):
        raise QoaError("truncated QOA frame payload")

    samples = []
    for _ in range(num_slices):
        for _ in range(channels):
            sl = struct.unpack_from(">Q", buf, pos)[0]
            pos += 8
            for _ in range(20):
                q = (sl >> 57) & 0x7
                sl = (sl << 3) & 0xFFFFFFFFFFFFFFFF
                samples.append(RAW_RESIDUAL[q])

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "frames": 1,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
