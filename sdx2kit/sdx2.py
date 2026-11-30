"""3DO SDX2 DPCM container parser and audio decoder."""
import struct
import zlib


class Sdx2Error(ValueError):
    pass


def _clip_s16(v: int) -> int:
    return max(-32768, min(32767, v))


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Sdx2Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 20 or buf[:8] != b"SDX2AUD0":
        raise Sdx2Error("invalid SDX2AUD0 header")

    channels, _flags, sample_rate, packet_count = struct.unpack_from("<HHII", buf, 8)
    if channels not in (1, 2):
        raise Sdx2Error("invalid channel count")
    if sample_rate == 0:
        raise Sdx2Error("invalid sample rate")

    pos = 20
    samples = []

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise Sdx2Error("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise Sdx2Error("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        prev = [0, 0]
        if channels == 1:
            for b in pkt:
                delta = (b - 128) * 128
                prev[0] = _clip_s16(prev[0] + delta)
                samples.append(prev[0])
        else:
            half = pkt_size // 2
            left = pkt[:half]
            right = pkt[half : half * 2]
            for lb, rb in zip(left, right):
                prev[0] = _clip_s16(prev[0] + (lb - 128) * 128)
                prev[1] = _clip_s16(prev[1] + (rb - 128) * 128)
                samples.append(prev[0])
                samples.append(prev[1])

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
