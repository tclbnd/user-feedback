"""RAD Game Tools ADPCM_IMA_RAD audio stream parser and decoder."""
import struct
import zlib


class RadAdpcmError(ValueError):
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
    step = STEP_TABLE[st[1]]
    idx = max(0, min(88, st[1] + INDEX_TABLE[nibble & 0x0F]))
    diff = ((2 * (nibble & 7) + 1) * step) >> 3
    pred = max(-32768, min(32767, st[0] - diff if (nibble & 8) else st[0] + diff))
    st[0] = pred
    st[1] = idx
    return pred


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise RadAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"RADADPCM":
        raise RadAdpcmError("invalid RADADPCM header")

    sample_rate, channels, _reserved, block_align, block_count = struct.unpack_from("<HBBHH", buf, 8)
    if sample_rate == 0 or channels not in (1, 2):
        raise RadAdpcmError("invalid RADADPCM parameters")

    hdr_bytes = 4 * channels
    if block_align <= hdr_bytes or 16 + block_count * block_align > len(buf):
        raise RadAdpcmError("invalid RADADPCM block layout")

    body_len = block_align - hdr_bytes
    samples = []
    pos = 16

    for _ in range(block_count):
        states = []
        for _ch in range(channels):
            pred, step_idx = struct.unpack_from("<hh", buf, pos)
            pos += 4
            states.append([pred, max(0, min(88, abs(step_idx) % 89))])
        body = buf[pos : pos + body_len]
        pos += body_len
        if channels == 1:
            st0 = states[0]
            for b in body:
                samples.append(_expand(st0, b >> 4))
                samples.append(_expand(st0, b & 0x0F))
        else:
            st0, st1 = states[0], states[1]
            for b in body:
                samples.append(_expand(st0, b >> 4))
                samples.append(_expand(st1, b & 0x0F))

    per_ch = len(samples) // channels
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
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
