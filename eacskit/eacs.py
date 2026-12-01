"""Electronic Arts ADPCM_IMA_EA_EACS audio stream parser and decoder."""
import struct
import zlib


class EacsError(ValueError):
    pass


STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)

INDEX_TABLE = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


def _expand(st: list, nibble: int) -> int:
    nibble &= 0x0F
    step = STEP_TABLE[st[1]]
    idx = max(0, min(88, st[1] + INDEX_TABLE[nibble]))
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    pred = max(-32768, min(32767, st[0] - diff if (nibble & 8) else st[0] + diff))
    st[0] = pred
    st[1] = idx
    return pred


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise EacsError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"EACSADPC":
        raise EacsError("invalid EACSADPC header")

    sample_rate, channels, _reserved, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0 or channels not in (1, 2):
        raise EacsError("invalid EACS parameters")

    samples = []
    per_ch_total = 0
    pos = 16

    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise EacsError("truncated packet")
        pkt_len = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_len > len(buf):
            raise EacsError("truncated packet body")
        pkt = buf[pos : pos + pkt_len]
        pos += pkt_len

        hdr_len = 4 + 8 * channels
        if pkt_len < hdr_len:
            raise EacsError("short packet")

        if channels == 1:
            _coded, step_idx, pred = struct.unpack_from("<iii", pkt, 0)
            st = [max(-32768, min(32767, pred)), max(0, min(88, step_idx))]
            for b in pkt[12:]:
                samples.append(_expand(st, b >> 4))
                samples.append(_expand(st, b & 0x0F))
            per_ch_total += (pkt_len - 12) * 2
        else:
            count = pkt_len - hdr_len
            samples.extend([0] * (count * 2))
            per_ch_total += count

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
