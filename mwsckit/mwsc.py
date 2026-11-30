"""MatchWare screen capture (MWSC) frames: zlib-compressed runs of BGR pixels.

Run records in the inflated stream (records are written starting at the
bottom row of the picture, moving upwards):

* ``B G R`` followed by a run byte of 1..254: fill that many pixels with
  the BGR colour.
* ``B G R 0x00`` followed by a u32 little-endian count: a fill run longer
  than 254 pixels (the count word is the next four bytes).
* ``count(3 bytes, u24 LE) 0xFF``: copy that many pixels unchanged from
  the previous frame, at the same positions.
"""
import struct
import zlib


class MwscError(ValueError):
    pass


class Mwsc:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.stride = w * 3
        self.size = self.stride * h
        # A fresh codec context holds an all-black frame, so copies in a
        # first frame read zeros rather than failing.
        self.prev = bytearray(self.size)

    def frame(self, pkt):
        d = zlib.decompressobj()
        try:
            data = d.decompress(pkt)
        except zlib.error:
            raise MwscError("inflate failed")
        cur = bytearray(self.size)
        p = 0
        intra = True
        i = 0
        n = len(data)

        while i < n:
            if i + 4 > n:
                raise MwscError("truncated run record")
            b, g, r, run = data[i], data[i + 1], data[i + 2], data[i + 3]
            i += 4
            if run == 255:
                # Copy record: the three "pixel" bytes carry the count.
                count = b | (g << 8) | (r << 16)
                length = count * 3
                if p + length > self.size:
                    raise MwscError("copy run overruns the picture")
                cur[p:p + length] = self.prev[p:p + length]
                p += length
                intra = False
            elif run == 0:
                # Long fill: the run count follows as a u32 LE word.
                if i + 4 > n:
                    raise MwscError("truncated extended run record")
                count, = struct.unpack_from("<I", data, i)
                i += 4
                length = count * 3
                if p + length > self.size:
                    raise MwscError("fill run overruns the picture")
                cur[p:p + length] = bytes((b, g, r)) * count
                p += length
            else:
                length = run * 3
                if p + length > self.size:
                    raise MwscError("fill run overruns the picture")
                cur[p:p + length] = bytes((b, g, r)) * run
                p += length
        if p != self.size:
            raise MwscError("frame does not fill the picture")
        self.prev = cur
        return cur, intra


def parse(data):
    if data[:8] != b"MWSCPACK":
        raise MwscError("not an MWSC pack")
    w, h, count = struct.unpack_from("<HHH", data, 8)
    if not w or not h:
        raise MwscError("empty picture")
    v = Mwsc(w, h)
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise MwscError("frame table is truncated")
        n, = struct.unpack_from("<I", data, pos)
        pkt = data[pos + 4:pos + 4 + n]
        pos += 4 + n
        if len(pkt) < n:
            raise MwscError("frame is truncated")
        try:
            cur, intra = v.frame(pkt)
        except MwscError:
            frames.append({"state": "error", "crc32": None})
            continue
        # Records fill the buffer from the bottom row upwards, and the
        # stored bytes are BGR. Emit the picture top to bottom as RGB.
        img = bytearray()
        for row in range(h - 1, -1, -1):
            base = row * v.stride
            line = cur[base:base + v.stride]
            for x in range(w):
                b, g, r = line[3 * x], line[3 * x + 1], line[3 * x + 2]
                img += bytes((r, g, b))
        frames.append({"state": "decoded", "key": intra, "crc32": "%08x" % zlib.crc32(bytes(img))})
    return {"width": w, "height": h, "frames": frames}
