"""Eurocom ADPCM_IMA_DAT4 audio stream parser and decoder."""
import struct
import zlib


class Dat4Error(ValueError):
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

CHANNEL_BLOCK_BYTES = 32


def _expand(st: list, nibble: int) -> int:
    step = STEP_TABLE[st[1]]
    idx = max(0, min(88, st[1] + INDEX_TABLE[nibble & 0x0F]))
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    pred = max(-32768, min(32767, st[0] - diff if (nibble & 8) else st[0] + diff))
    st[0] = pred
    st[1] = idx
    return pred


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise Dat4Error("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"DAT4AUD0":
        raise Dat4Error("invalid DAT4AUD0 header")

    sample_rate, channels, _reserved, block_count = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0 or not (1 <= channels <= 6):
        raise Dat4Error("invalid DAT4 parameters")

    group_size = CHANNEL_BLOCK_BYTES * channels
    if 16 + block_count * group_size > len(buf):
        raise Dat4Error("truncated DAT4 payload")

    samples = []
    pos = 16
    for _ in range(block_count):
        states = []
        for _ch in range(channels):
            pred, idx = struct.unpack_from("<hH", buf, pos)
            pos += 4
            states.append([pred, idx % 89])
        data_bytes = buf[pos : pos + 28 * channels]
        pos += 28 * channels
        for i, b in enumerate(data_bytes):
            ch = i % channels
            samples.append(_expand(states[ch], b & 0x0F))
            samples.append(_expand(states[ch], b >> 4))

    per_ch = block_count * 56
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "blocks": block_count,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
