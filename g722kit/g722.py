"""ITU-T G.722 dual-subband speech container parser and baseline decoder."""
import struct
import zlib

from .tables import HIGH_INV_QUANT, LOW_INV_QUANT6


class G722Error(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise G722Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"G722STRM":
        raise G722Error("invalid G722STRM header")

    sample_rate, bits_per_cw, _flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise G722Error("invalid sample rate")

    samples: list[int] = []
    pos = 16
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise G722Error("truncated packet header")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise G722Error("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        low_pred = 0
        high_pred = 0
        for byte in pkt:
            ihigh = (byte >> 6) & 3
            ilow = byte & 0x3F
            rlow = _clip_s16(((8 * LOW_INV_QUANT6[ilow]) >> 10) + low_pred)
            rhigh = _clip_s16(((2 * HIGH_INV_QUANT[ihigh]) >> 10) + high_pred)
            low_pred = rlow
            high_pred = rhigh
            samples.append(_clip_s16(rlow + rhigh))
            samples.append(_clip_s16(rlow - rhigh))

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "sample_rate": sample_rate,
        "bits_per_codeword": bits_per_cw,
        "bitrate": bits_per_cw * 8000,
        "packets": packet_count,
        "samples": len(samples),
        "duration": round(len(samples) / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
