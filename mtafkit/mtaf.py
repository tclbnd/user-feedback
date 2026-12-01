"""Konami ADPCM_MTAF container parser and audio decoder."""
import struct
import zlib

IMA_STEP_TABLE = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
    19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
    130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
    337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
    2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
    5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)

IMA_INDEX_TABLE = (
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
)


class MtafError(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _expand_nibble(state: list[int], nibble: int) -> int:
    step = IMA_STEP_TABLE[state[1]]
    delta = nibble & 7
    diff = ((2 * delta + 1) * step) >> 3
    pred = state[0] - diff if (nibble & 8) else state[0] + diff
    state[0] = _clip_s16(pred)
    state[1] = max(0, min(88, state[1] + IMA_INDEX_TABLE[nibble]))
    return state[0]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise MtafError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"MTAFSTRM":
        raise MtafError("invalid MTAFSTRM header")

    sample_rate, channels, _flags, packet_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0 or channels == 0:
        raise MtafError("invalid MTAF stream parameters")

    samples: list[int] = []
    pos = 16
    for _ in range(packet_count):
        if pos + 4 > len(buf):
            raise MtafError("truncated packet length")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise MtafError("truncated packet payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size

        pairs = max(1, channels // 2)
        hdr_len = 16 * pairs
        if len(pkt) < hdr_len:
            raise MtafError("packet smaller than block header")

        states = []
        for ch in range(0, channels, 2):
            base = (ch // 2) * 16
            p0 = struct.unpack_from("<h", pkt, base)[0]
            s0 = min(88, struct.unpack_from("<H", pkt, base + 2)[0])
            p1 = struct.unpack_from("<h", pkt, base + 4)[0]
            s1 = min(88, struct.unpack_from("<H", pkt, base + 6)[0])
            states.append([p0, s0])
            if ch + 1 < channels:
                states.append([p1, s1])

        body = pkt[hdr_len:]
        idx = 0
        for b in body:
            ch = idx % channels
            samples.append(_expand_nibble(states[ch], b >> 4))
            samples.append(_expand_nibble(states[ch], b & 0x0F))
            idx += 1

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
