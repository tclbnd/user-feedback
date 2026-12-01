"""Intel Indeo 2 (.iv2): RT21 VLC and YUV410P video decoder."""
import struct
import zlib

from .tables import IR2_DELTA_TABLES, IR2_TAB

MAGIC = b"IR2VID00"


class Iv2Error(ValueError):
    pass


def _build_vlc():
    code = 0
    table = [None] * (1 << 14)
    for sym, length in IR2_TAB:
        raw = code >> (32 - length)
        rev = 0
        for b in range(length):
            if raw & (1 << (length - 1 - b)):
                rev |= 1 << b
        step = 1 << length
        for v in range(rev, 1 << 14, step):
            table[v] = (sym, length)
        code += 1 << (32 - length)
    return table


VLC_TABLE = _build_vlc()


class LeBits:
    def __init__(self, d):
        self.d = d
        self.p = 0
        self.total = len(d) * 8

    def left(self):
        return self.total - self.p

    def get_code(self):
        v = 0
        for b in range(14):
            pos = self.p + b
            if pos < self.total:
                if (self.d[pos >> 3] >> (pos & 7)) & 1:
                    v |= 1 << b
        entry = VLC_TABLE[v]
        if entry is None:
            return -1
        sym, length = entry
        self.p += length
        return sym


def decode_frame(pkt, width, height, planes):
    if len(pkt) <= 48:
        raise Iv2Error("Indeo 2 packet too small")
    if pkt[18] == 0:
        raise Iv2Error("inter frames are not supported")
    ltab = pkt[0x22] & 3
    ctab = pkt[0x22] >> 2
    if ctab > 3:
        raise Iv2Error("invalid chroma table index")
    gb = LeBits(pkt[48:])
    yp, up, vp = planes
    cw, ch = width >> 2, height >> 2
    for dst, w, h, tab in ((yp, width, height, IR2_DELTA_TABLES[ltab]),
                           (up, cw, ch, IR2_DELTA_TABLES[ctab]),
                           (vp, cw, ch, IR2_DELTA_TABLES[ctab])):
        for row in range(h):
            out = 0
            base = row * w
            while out < w:
                c = gb.get_code()
                if c >= 0x80:
                    run = (c - 0x7F) * 2
                    dst[base + out:base + out + run] = bytes([0x80]) * run
                    out += run
                else:
                    if c <= 0:
                        raise Iv2Error("invalid VLC")
                    dst[base + out] = tab[c * 2]
                    dst[base + out + 1] = tab[c * 2 + 1]
                    out += 2
    blob = bytes(yp) + bytes(up) + bytes(vp)
    return {"ok": True, "kind": "intra", "crc32": "%08x" % zlib.crc32(blob)}


def parse(data):
    if len(data) < 14 or data[:8] != MAGIC:
        raise Iv2Error("not an Indeo 2 stream")
    width, height, count = struct.unpack_from("<HHH", data, 8)
    if width < 8 or height < 8 or (width & 7) or (height & 3):
        raise Iv2Error("invalid Indeo 2 dimensions")
    planes = [
        bytearray(width * height),
        bytearray((width >> 2) * (height >> 2)),
        bytearray((width >> 2) * (height >> 2)),
    ]
    pos = 14
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise Iv2Error("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise Iv2Error("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            frames.append(decode_frame(pkt, width, height, planes))
        except Iv2Error:
            frames.append({"ok": False, "kind": None, "crc32": None})
    return {"width": width, "height": height, "frames": frames}
