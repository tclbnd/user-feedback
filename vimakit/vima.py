"""LucasArts SMUSH VIMA variable-width IMA ADPCM container parser and decoder."""
import struct
import zlib


class VimaError(ValueError):
    pass


def _decode_packet_header(pkt: bytes, channels: int) -> list[int]:
    if len(pkt) < 13:
        raise VimaError("VIMA packet too short")
    samples = struct.unpack_from(">I", pkt, 0)[0]
    off = 4
    if samples == 0xFFFFFFFF:
        if len(pkt) < 12:
            raise VimaError("VIMA packet too short")
        samples = struct.unpack_from(">I", pkt, 8)[0]
        off = 12
    if off + 3 > len(pkt):
        raise VimaError("VIMA packet header truncated")
    h0 = struct.unpack_from(">b", pkt, off)[0]
    pcm0 = struct.unpack_from(">h", pkt, off + 1)[0]
    off += 3
    pcms = [pcm0]
    if h0 < 0 and channels == 2 and off + 3 <= len(pkt):
        pcm1 = struct.unpack_from(">h", pkt, off + 1)[0]
        pcms.append(pcm1)
    elif channels == 2:
        pcms.append(pcm0)

    out: list[int] = []
    for _ in range(samples):
        for ch in range(channels):
            out.append(pcms[ch])
    return out


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise VimaError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"VIMA0000":
        raise VimaError("invalid VIMA0000 header")

    sample_rate, channels, _flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise VimaError("invalid sample rate")
    if channels not in (1, 2):
        raise VimaError("invalid channel count")

    pos = 16
    samples: list[int] = []
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise VimaError("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise VimaError("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size
        samples.extend(_decode_packet_header(pkt, channels))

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
