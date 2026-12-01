"""Q-Team QPEG video streams (.qpeg): decode frame packets onto an 8-bit picture."""
import struct
import zlib

MAGIC = b"QPEGSEQ0"


class QpegError(ValueError):
    pass


class Reader:
    def __init__(self, d, p=0):
        self.d, self.p = d, p

    def left(self):
        return max(0, len(self.d) - self.p)

    def byte(self):
        if self.p >= len(self.d):
            return 0
        v = self.d[self.p]
        self.p += 1
        return v

    def take(self, n):
        out = self.d[self.p:self.p + n]
        self.p += len(out)
        return out


def _decode_intra(gb, w, h):
    dst = bytearray(w * h)
    pos = 0
    end = w * h
    while gb.left() > 0 and pos < end:
        code = gb.byte()
        run = copy = 0
        if code == 0xFC:
            break
        if code >= 0xF8:
            c0, c1 = gb.byte(), gb.byte()
            run = ((code & 7) << 16) + (c0 << 8) + c1 + 1
        elif code >= 0xF0:
            c0 = gb.byte()
            run = ((code & 0xF) << 8) + c0 + 1
        elif code >= 0xE0:
            run = (code & 0x1F) + 1
        elif code >= 0xC0:
            c0, c1 = gb.byte(), gb.byte()
            copy = ((code & 0x3F) << 16) + (c0 << 8) + c1
        elif code >= 0x80:
            c0 = gb.byte()
            copy = ((code & 0x7F) << 8) + c0
        else:
            copy = code + 1
        if run:
            p = gb.byte()
            step = min(run, end - pos)
            dst[pos:pos + step] = bytes([p]) * step
            pos += step
        else:
            step = min(copy, gb.left(), end - pos)
            dst[pos:pos + step] = gb.take(step)
            pos += step
    return dst


def parse(data):
    if len(data) < 14 + 768 or data[:8] != MAGIC:
        raise QpegError("not a QPEG stream")
    w, h, count = struct.unpack_from("<HHH", data, 8)
    if not w or not h:
        raise QpegError("empty dimensions")
    pal = [(data[14 + 3 * i], data[14 + 3 * i + 1], data[14 + 3 * i + 2]) for i in range(256)]
    pos = 14 + 768
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise QpegError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise QpegError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        if len(pkt) < 0x86:
            frames.append({"ok": False, "kind": None, "crc32": None})
            continue
        delta = pkt[133]
        if delta != 0x10:
            raise QpegError("inter frames are not supported")
        pic = _decode_intra(Reader(pkt, 134), w, h)
        rgb = b"".join(bytes(pal[v]) for v in pic)
        frames.append({"ok": True, "kind": "intra", "crc32": "%08x" % zlib.crc32(rgb)})
    return {"width": w, "height": h, "frames": frames}
