"""Duck Corp ADPCM_IMA_DK4 audio container parser and decoder."""
import struct
import zlib

ADPCM_STEP_TABLE = (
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


class Dk4Error(ValueError):
    pass


def _clip_s16(val: int) -> int:
    return max(-32768, min(32767, val))


def _expand_nibble(state: list[int], nibble: int) -> int:
    step = ADPCM_STEP_TABLE[state[1]]
    diff = step >> 3
    if nibble & 4:
        diff += step
    if nibble & 2:
        diff += step >> 1
    if nibble & 1:
        diff += step >> 2
    pred = state[0] - diff if (nibble & 8) else state[0] + diff
    state[0] = _clip_s16(pred)
    state[1] = max(0, min(88, state[1] + IMA_INDEX_TABLE[nibble]))
    return state[0]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Dk4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"DK4AUDIO":
        raise Dk4Error("invalid DK4AUDIO header")

    sample_rate, channels, _flags, block_align, block_count = struct.unpack_from("<HBBHH", buf, 8)
    if sample_rate == 0:
        raise Dk4Error("invalid sample rate")
    if channels not in (1, 2):
        raise Dk4Error("unsupported channel count")

    samples: list[int] = []
    pos = 16

    for _ in range(block_count):
        if pos + 4 > len(buf):
            raise Dk4Error("truncated block length")
        pkt_size = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        if pos + pkt_size > len(buf):
            raise Dk4Error("truncated block payload")
        pkt = buf[pos : pos + pkt_size]
        pos += pkt_size
        if len(pkt) < 4 * channels:
            raise Dk4Error("block shorter than channel headers")

        states = []
        hdr_off = 0
        for _ch in range(channels):
            pred = struct.unpack_from("<h", pkt, hdr_off)[0]
            idx = max(0, min(88, pkt[hdr_off + 2]))
            hdr_off += 4
            states.append([pred, idx])

        payload = pkt[hdr_off:]
        if channels == 1:
            for byte in payload:
                samples.append(_expand_nibble(states[0], byte & 0x0F))
                samples.append(_expand_nibble(states[0], byte >> 4))
        else:
            for i in range(0, len(payload) - (len(payload) & 1), 2):
                bl, br = payload[i], payload[i + 1]
                l0 = _expand_nibble(states[0], bl & 0x0F)
                l1 = _expand_nibble(states[0], bl >> 4)
                r0 = _expand_nibble(states[1], br & 0x0F)
                r1 = _expand_nibble(states[1], br >> 4)
                samples.extend((l0, r0, l1, r1))

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "block_align": block_align,
        "blocks": block_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
