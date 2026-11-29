"""SMPTE 302M AES3 broadcast audio packet unpacker."""
import struct
import zlib


class S302mError(ValueError):
    pass


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise S302mError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 8 or buf[:4] != b"S302":
        raise S302mError("missing S302 container header")
    non_pcm_mode, reserved, num_packets = struct.unpack_from("<BBH", buf, 4)
    pos = 8
    out_bytes = bytearray()
    total_samples = 0
    first_ch = 0
    first_bits = 0
    for _ in range(num_packets):
        if pos + 4 > len(buf):
            raise S302mError("truncated packet")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len
        h = struct.unpack_from(">I", pkt, 0)[0]
        channels = ((h >> 14) & 3) * 2 + 2
        bits = ((h >> 4) & 3) * 4 + 16
        payload = pkt[4:]
        if bits != 16:
            raise S302mError("20-bit and 24-bit SMPTE 302M modes are not supported yet")
        u16s = []
        for i in range(0, len(payload) - 4, 5):
            u16s.append((payload[i + 1] << 8) | payload[i])
            u16s.append((((payload[i + 4] & 0xF0) << 12) & 0xFFFF) | (payload[i + 3] << 4) | (payload[i + 2] >> 4))
        first_ch = first_ch or channels
        first_bits = first_bits or bits
        total_samples += len(u16s) // channels
        out_bytes.extend(struct.pack(f"<{len(u16s)}H", *u16s))
    signed = struct.unpack(f"<{len(out_bytes) // 2}h", out_bytes) if out_bytes else ()
    return {
        "sample_rate": 48000,
        "channels": first_ch,
        "layout": "stereo" if first_ch == 2 else "",
        "bits": first_bits,
        "sample_fmt": "s16le" if first_bits == 16 else "",
        "packets": num_packets,
        "samples": total_samples,
        "non_pcm_types": [],
        "peak": max((abs(v) for v in signed), default=0),
        "crc32": f"{zlib.crc32(out_bytes) & 0xFFFFFFFF:08x}",
    }
