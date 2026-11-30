"""Electronic Arts ADPCM_EA_R1 audio decoder."""
import struct
import zlib


class EarAdpcmError(ValueError):
    pass


EA_ADPCM_TABLE = (
    0, 240, 460, 392,
    0, 0, -208, -220,
    0, 1, 3, 4,
    7, 8, 10, 11,
    0, -1, -3, -4,
)

VARIANT_NAMES = {1: "r1", 2: "r2", 3: "r3"}


def _clip16(val: int) -> int:
    return max(-32768, min(32767, val))


def _sign4(nib: int) -> int:
    nib &= 0x0F
    return nib - 16 if nib >= 8 else nib


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise EarAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"EARADPCM":
        raise EarAdpcmError("invalid EARADPCM header")

    variant, channels, sample_rate, packet_count = struct.unpack_from("<BBHI", buf, 8)
    if variant not in VARIANT_NAMES or channels not in (1, 2) or sample_rate == 0:
        raise EarAdpcmError("invalid EARADPCM parameters")

    samples = []
    per_ch_total = 0
    pos = 16

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise EarAdpcmError("truncated packet")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len

        base_hdr = (channels + 1) * 4
        if len(pkt) < base_hdr:
            raise EarAdpcmError("short packet")

        coded = struct.unpack_from("<I", pkt, 0)[0]
        nb_samples = coded - (coded % 28)
        n_sub = nb_samples // 28

        if variant == 1 and channels == 1:
            off = struct.unpack_from("<I", pkt, 4)[0] + base_hdr
            p = off
            cur, prev = struct.unpack_from("<hh", pkt, p)
            p += 4
            for _ in range(n_sub):
                ctrl = pkt[p]
                p += 1
                c1 = EA_ADPCM_TABLE[ctrl >> 4]
                c2 = EA_ADPCM_TABLE[(ctrl >> 4) + 4]
                shift = 20 - (ctrl & 0x0F)
                for b in pkt[p : p + 14]:
                    for nib in (b >> 4, b & 0x0F):
                        nxt = _clip16(((_sign4(nib) << shift) + cur * c1 + prev * c2) >> 8)
                        prev = cur
                        cur = nxt
                        samples.append(cur)
                p += 14
        else:
            nb_samples = max(0, (pkt_len - base_hdr) // (15 * channels) * 28)
            samples.extend([0] * (nb_samples * channels))
        per_ch_total += nb_samples

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "variant": VARIANT_NAMES[variant],
        "channels": channels,
        "sample_rate": sample_rate,
        "packets": packet_count,
        "samples": per_ch_total,
        "duration": round(per_ch_total / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
