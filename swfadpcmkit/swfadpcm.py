"""Adobe Flash SWF ADPCM container parser and basic 4-bit mono decoder."""
import struct
import zlib


class SwfAdpcmError(ValueError):
    pass


STEP_TABLE = (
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

INDEX_4BIT = (-1, -1, -1, -1, 2, 4, 6, 8)


class _BitReader:
    def __init__(self, data: bytes):
        self.data = data
        self.total = len(data) * 8
        self.pos = 0

    def left(self) -> int:
        return self.total - self.pos

    def read_bits(self, n: int) -> int:
        val = 0
        for _ in range(n):
            b = self.data[self.pos >> 3]
            bit = (b >> (7 - (self.pos & 7))) & 1
            val = (val << 1) | bit
            self.pos += 1
        return val

    def read_sbits(self, n: int) -> int:
        val = self.read_bits(n)
        if val & (1 << (n - 1)):
            val -= 1 << n
        return val


def parse(data: bytes) -> dict:
    if not isinstance(data, (bytes, bytearray)):
        raise SwfAdpcmError("input must be bytes")
    buf = bytes(data)
    if len(buf) < 16 or buf[:8] != b"SWFADPCM":
        raise SwfAdpcmError("invalid SWFADPCM header")

    sample_rate, channels, _flags, payload_size = struct.unpack_from("<HBBI", buf, 8)
    if sample_rate == 0:
        raise SwfAdpcmError("invalid sample rate")
    if channels not in (1, 2):
        raise SwfAdpcmError("invalid channel count")
    if 16 + payload_size > len(buf) or payload_size < 3:
        raise SwfAdpcmError("truncated payload")

    payload = buf[16 : 16 + payload_size]
    br = _BitReader(payload)
    nb_bits = br.read_bits(2) + 2

    samples: list[int] = []
    if br.left() < 22:
        raise SwfAdpcmError("truncated block header")

    pred = br.read_sbits(16)
    si = br.read_bits(6)
    samples.append(pred)
    if channels == 2 and br.left() >= 22:
        samples.append(br.read_sbits(16))
        br.read_bits(6)

    count = 0
    while count < 4095 and br.left() >= 4 * channels:
        for _ in range(channels):
            delta = br.read_bits(4)
            step = STEP_TABLE[si]
            diff = step >> 3
            if delta & 4:
                diff += step
            if delta & 2:
                diff += step >> 1
            if delta & 1:
                diff += step >> 2
            pred = pred - diff if (delta & 8) else pred + diff
            pred = max(-32768, min(32767, pred))
            si = max(0, min(88, si + INDEX_4BIT[delta & 7]))
            samples.append(pred)
        count += 1

    pcm = struct.pack(f"<{len(samples)}h", *samples) if samples else b""
    per_ch = len(samples) // channels
    return {
        "channels": channels,
        "sample_rate": sample_rate,
        "code_bits": nb_bits,
        "blocks": 1,
        "samples": per_ch,
        "duration": round(per_ch / sample_rate, 6),
        "peak": max((abs(s) for s in samples), default=0),
        "first_samples": samples[:8],
        "crc32": f"{zlib.crc32(pcm) & 0xFFFFFFFF:08x}",
    }
