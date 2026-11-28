"""Duck DK3 ADPCM sound (.dk3): stereo sum/difference IMA ADPCM blocks."""
import zlib

STEP = (7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
        107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
        876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428,
        4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350,
        22385, 24623, 27086, 29794, 32767)
INDEX = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


class Dk3Error(ValueError):
    pass


class Channel:
    def __init__(self, index):
        # Every DK3 block restarts both predictors from zero; only the step
        # indices are carried in the block header.
        self.pred, self.index = 0, max(0, min(88, index))

    def expand(self, nib):
        step = STEP[self.index]
        diff = ((2 * (nib & 7) + 1) * step) >> 3
        p = self.pred - diff if nib & 8 else self.pred + diff
        self.pred = max(-32768, min(32767, p))
        self.index = max(0, min(88, self.index + INDEX[nib]))


# A block groups its coded frames in sets of 16.  Each set is 12 bytes
# (24 nibbles): the first 8 frames code the sum (S) and difference (D)
# channels together (16 nibbles), the next 8 frames code the sum only
# (8 nibbles), with D held at its last predictor value.
_GROUP_BYTES = 12


def block(buf):
    """Decode one block; returns the left and right samples."""
    if len(buf) < 16:
        return [], []
    # The block header repeats the container parameters in bytes 0..9 and
    # carries a position stamp in 10..13.  The only codec state is the two
    # IMA step indices at offsets 14 (sum) and 15 (difference).
    s = Channel(buf[14])
    d = Channel(buf[15])
    pos, top, last = 16, False, 0

    def nib():
        nonlocal pos, top, last
        if top:
            top = False
            return last & 0x0F
        last = buf[pos] if pos < len(buf) else 0
        pos += 1
        top = True
        return last >> 4

    left, right = [], []
    # Whole 16-frame groups only; a truncated final group (the last block may
    # be shorter) does not contain enough nibbles and is skipped.
    groups = (len(buf) - 16) // _GROUP_BYTES
    for _ in range(groups):
        # 8 frames with both sum and difference coded.
        for _ in range(8):
            s.expand(nib())
            d.expand(nib())
            left.append(max(-32768, min(32767, s.pred - d.pred)))
            right.append(max(-32768, min(32767, s.pred + d.pred)))
        # 8 frames coded on the sum channel alone; D keeps its predictor.
        for _ in range(8):
            s.expand(nib())
            left.append(max(-32768, min(32767, s.pred - d.pred)))
            right.append(max(-32768, min(32767, s.pred + d.pred)))
    return left, right


def parse(data):
    if len(data) < 16 or data[:8] != b"DK3SOUND":
        raise Dk3Error("not a DK3 sound file")
    rate = int.from_bytes(data[8:12], "little")
    channels = data[12] | data[13] << 8
    align = data[14] | data[15] << 8
    if channels != 2:
        raise Dk3Error("DK3 sound is always stereo")
    if align < 16:
        raise Dk3Error("block size is too small")
    body = data[16:]
    left, right, blocks = [], [], 0
    for k in range(0, len(body), align):
        l, r = block(body[k:k + align])
        if l:
            blocks += 1
        left += l
        right += r
    chans = []
    for v in (left, right):
        raw = b"".join(x.to_bytes(2, "little", signed=True) for x in v)
        chans.append({"samples": len(v), "peak": max((abs(x) for x in v), default=0), "sum": sum(v),
                      "crc32": "%08x" % zlib.crc32(raw)})
    return {"rate": rate, "channels": 2, "block_size": align, "blocks": blocks, "frames": len(left),
            "duration": round(len(left) / rate, 4) if rate else None, "left": chans[0], "right": chans[1]}
