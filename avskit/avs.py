"""Creature Shock AVS video (.avs): palette blocks and vector-quantised 318 x 198 frames."""
import zlib

W, H = 318, 198
# Block width and height in pixels for each video sub-type.  Change frames of
# sub-type 3 are 2 pixels wide by 3 high (not the other way round).
SIZES = {0: (3, 3), 1: (3, 3), 2: (2, 2), 3: (2, 3)}


class AvsError(ValueError):
    pass


def _component(c):
    """Expand a 6-bit DAC value to 8 bits the way the game's player does."""
    return (c << 2) | (c >> 4)


class Decoder:
    def __init__(self):
        self.pic = bytearray(W * H)
        self.pal = [(0, 0, 0)] * 256

    def frame(self, buf):
        p = 0
        while True:
            if p + 4 > len(buf):
                raise AvsError("block header is truncated")
            sub, typ = buf[p], buf[p + 1]
            p += 4
            if typ == 3:
                if p + 4 > len(buf):
                    raise AvsError("palette header is truncated")
                first = buf[p] | buf[p + 1] << 8
                count = buf[p + 2] | buf[p + 3] << 8
                p += 4
                if len(buf) - p < 3 * count:
                    raise AvsError("palette block is damaged")
                for i in range(count):
                    if first + i >= 256:
                        break
                    off = p + 3 * i
                    self.pal[first + i] = tuple(_component(c) for c in buf[off:off + 3])
                p += 3 * count
                continue
            break
        if typ != 1:
            raise AvsError("not a video block")
        if sub not in SIZES:
            raise AvsError("unknown frame type %d" % sub)
        vw, vh = SIZES[sub]
        n = vw * vh
        if len(buf) - p < 256 * n:
            raise AvsError("vector table is truncated")
        vec = buf[p:p + 256 * n]
        t = p + 256 * n
        cols, rows = W // vw, H // vh
        bits = None
        if sub != 0:
            # The change map has one bit per block, padded to whole bytes at
            # the end of every block row, with the leftmost block in the high
            # bit of each byte.
            row_bytes = (cols + 7) // 8
            size = row_bytes * rows
            if len(buf) - t < size:
                raise AvsError("change map is truncated")
            bits = buf[t:t + size]
            t += size
        for by in range(rows):
            y = by * vh
            for bx in range(cols):
                x = bx * vw
                take = True
                if bits is not None:
                    bit = by * row_bytes + (bx >> 3)
                    take = bits[bit] >> (7 - (bx & 7)) & 1
                if take:
                    if t >= len(buf):
                        raise AvsError("vector indices are truncated")
                    v = vec[buf[t] * n:(buf[t] + 1) * n]
                    t += 1
                    for r in range(vh):
                        dst = (y + r) * W + x
                        for j in range(vw):
                            self.pic[dst + j] = v[r * vw + j]
        return sub == 0


def parse(data):
    if len(data) < 10 or data[:8] != b"AVSMOVIE":
        raise AvsError("not an AVS movie")
    count = data[8] | data[9] << 8
    pos = 10
    dec = Decoder()
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise AvsError("frame table is truncated")
        n = int.from_bytes(data[pos:pos + 4], "little")
        body = data[pos + 4:pos + 4 + n]
        if len(body) < n:
            raise AvsError("frame data is truncated")
        pos += 4 + n
        try:
            key = dec.frame(body)
            ok = True
        except (AvsError, IndexError):
            key, ok = False, False
        rgb = b"".join(bytes(dec.pal[v]) for v in dec.pic)
        frames.append({"ok": ok, "key": key, "crc32": "%08x" % zlib.crc32(rgb)})
    return {"width": W, "height": H, "frames": frames}
