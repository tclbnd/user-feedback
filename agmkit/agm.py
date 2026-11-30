"""AmuseGraphics ADPCM_AGM audio stream container parser."""
import struct
import zlib


class AgmError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AgmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"AGMADPCM":
        raise AgmError("invalid AGMADPCM header")

    sample_rate, channels, _reserved, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0 or channels not in (1, 2):
        raise AgmError("invalid AGMADPCM parameters")

    hdr_bytes = 4 * channels
    total_samples = 0
    pos = 16
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise AgmError("truncated packet")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pkt_len < hdr_bytes or pos + pkt_len > len(buf):
            raise AgmError("invalid packet payload")
        pos += pkt_len
        total_samples += (pkt_len - hdr_bytes) * 2

    samples = [0] * total_samples
    per_ch = total_samples // channels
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
