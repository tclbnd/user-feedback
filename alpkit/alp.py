"""High Voltage Software ALP (.tun/.pcm/.alp) container and ADPCM_IMA_ALP decoder."""
import struct
import zlib


class AlpError(ValueError):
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


def _expand(st, nib):
    step = STEP_TABLE[st[1]]
    diff = ((nib & 7) * step) >> 2
    pred = st[0] - diff if (nib & 8) else st[0] + diff
    st[0] = max(-32768, min(32767, pred))
    st[1] = max(0, min(88, st[1] + INDEX_TABLE[nib & 0x0F]))
    return st[0]


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise AlpError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 8 or buf[0:4] != b"ALP ":
        raise AlpError("invalid ALP magic")
    hdr_size = struct.unpack_from("<I", buf, 4)[0]
    if hdr_size not in (8, 12):
        raise AlpError("invalid ALP header")
    if len(buf) < 8 + hdr_size:
        raise AlpError("invalid ALP header")
    if buf[8:13] != b"ADPCM":
        raise AlpError("missing ADPCM marker")
    channels = buf[15]
    if channels not in (1, 2):
        raise AlpError("invalid channel count")
    variant = "tun" if hdr_size == 8 else "pcm"
    sample_rate = 22050 if hdr_size == 8 else struct.unpack_from("<I", buf, 16)[0]
    if sample_rate == 0 or sample_rate > 44100:
        raise AlpError("unsupported sample rate")
    payload = buf[8 + hdr_size :]
    if channels == 2 and len(payload) % 2:
        raise AlpError("misaligned stereo payload")
    st = [[0, 0] for _ in range(channels)]
    samples = []
    if channels == 1:
        for b in payload:
            samples.append(_expand(st[0], b >> 4))
            samples.append(_expand(st[0], b & 0x0F))
    else:
        for i in range(0, len(payload), 2):
            left, right = payload[i], payload[i + 1]
            samples.append(_expand(st[0], left >> 4))
            samples.append(_expand(st[1], right >> 4))
            samples.append(_expand(st[0], left & 0x0F))
            samples.append(_expand(st[1], right & 0x0F))
    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    samples_per_ch = len(samples) // channels
    return {
        "variant": variant,
        "channels": channels,
        "sample_rate": sample_rate,
        "samples": samples_per_ch,
        "duration": round(samples_per_ch / sample_rate, 6) if sample_rate else 0.0,
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
