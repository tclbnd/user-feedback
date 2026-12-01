"""Cuberoot-Delta-Exact CBD2_DPCM audio stream parser and decoder."""
import struct
import zlib


class Cbd2Error(ValueError):
    pass


DELTA_TABLE = tuple((i * i * i) // 32 for i in range(-128, 128))


def _wrap16(val: int) -> int:
    val &= 0xFFFF
    return val - 0x10000 if val >= 0x8000 else val


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Cbd2Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"CBD2DPCM":
        raise Cbd2Error("invalid CBD2DPCM header")

    sample_rate, channels, _reserved, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0 or channels not in (1, 2):
        raise Cbd2Error("invalid CBD2 parameters")

    stereo = channels - 1
    samples = []
    per_ch_total = 0
    pos = 16

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise Cbd2Error("truncated packet length")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_len > len(buf):
            raise Cbd2Error("truncated packet payload")
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len

        state = [0, 0]
        ch = 0
        for b in pkt:
            n = b - 128
            if n & 1:
                state[ch] = 0
            state[ch] = _wrap16(state[ch] + DELTA_TABLE[n + 128])
            samples.append(state[ch])
            ch ^= stereo

        per_ch_total += pkt_len // channels

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch_total,
        "duration": round(per_ch_total / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
