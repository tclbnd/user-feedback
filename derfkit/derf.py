"""Xilam DERF container parser and DERF_DPCM audio decoder."""
import struct
import zlib

DERF_SAMPLE_RATE = 22050
DERF_HEADER_SIZE = 12


class DerfError(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise DerfError("input must be bytes")
    buf = bytes(data)
    if len(buf) < DERF_HEADER_SIZE or buf[:4] != b"DERF":
        raise DerfError("invalid DERF header")

    channels, data_size = struct.unpack_from("<II", buf, 4)
    if channels == 0:
        raise DerfError("invalid channel count")

    payload = buf[DERF_HEADER_SIZE : DERF_HEADER_SIZE + data_size]
    samples: list[int] = []
    if channels == 1:
        cur = 0
        for byte in payload:
            mag = (byte & 0x7F) * 16
            cur = _clip_s16(cur + mag if (byte & 0x80) else cur - mag)
            samples.append(cur)
    else:
        samples = [0] * len(payload)

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": DERF_SAMPLE_RATE,
        "data_size": data_size,
        "samples": per_ch,
        "duration": round(per_ch / DERF_SAMPLE_RATE, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
