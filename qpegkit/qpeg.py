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


def _signed(v):
    return v - 256 if v >= 128 else v


def _decode_intra(gb, w, h):
    end = w * h
    dst = bytearray(end)
    pos = 0
    while gb.left() > 0 and pos < end:
        code = gb.byte()
        if code == 0xFC:
            break
        # Every QPEG count is inclusive: the stored field N renders N + 1 pixels.
        if code >= 0xF8:
            cnt = ((code & 7) << 16) + (gb.byte() << 8) + gb.byte()
            run = True
        elif code >= 0xF0:
            cnt = ((code & 0xF) << 8) + gb.byte()
            run = True
        elif code >= 0xE0:
            cnt = code & 0x1F
            run = True
        elif code >= 0xC0:
            cnt = ((code & 0x3F) << 16) + (gb.byte() << 8) + gb.byte()
            run = False
        elif code >= 0x80:
            cnt = ((code & 0x7F) << 8) + gb.byte()
            run = False
        else:
            cnt = code
            run = False
        cnt += 1
        step = min(cnt, end - pos)
        if run:
            p = gb.byte()
            dst[pos:pos + step] = bytes([p]) * step
        else:
            step = min(step, gb.left())
            dst[pos:pos + step] = gb.take(step)
        pos += step
    # The coded stream stores rows bottom to top; emit the picture top to bottom.
    return b"".join(bytes(dst[r * w:(r + 1) * w]) for r in range(h - 1, -1, -1))


def _decode_inter(gb, w, h, prev):
    end = w * h
    ref = prev if prev is not None else bytes(end)
    dst = bytearray(ref)
    pos = 0
    while gb.left() > 0 and pos < end:
        code = gb.byte()
        if code == 0xFC:
            # End of line: move the cursor to the start of the next row.
            pos = ((pos // w) + 1) * w
            continue
        if code & 0x80:
            # Motion compensation: (code & 0x7F) + 1 pixels copied from the
            # reference frame through a signed (dx, dy) displacement.
            cnt = (code & 0x7F) + 1
            dx = _signed(gb.byte())
            dy = _signed(gb.byte())
            for _ in range(cnt):
                if pos >= end:
                    break
                tx, ty = pos % w, pos // w
                sx = min(max(tx + dx, 0), w - 1)
                sy = min(max(ty + dy, 0), h - 1)
                dst[pos] = ref[sy * w + sx]
                pos += 1
        else:
            # Raw copy of code + 1 coded pixels.
            cnt = code + 1
            step = min(cnt, end - pos, gb.left())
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
    prev = None
    for _ in range(count):
        if pos + 4 > len(data):
            raise QpegError("frame table truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise QpegError("frame payload truncated")
        pkt = data[pos:pos + n]
        pos += n
        if len(pkt) <= 0x86:
            frames.append({"ok": False, "kind": None, "crc32": None})
            prev = None
            continue
        delta = pkt[133]
        gb = Reader(pkt, 134)
        if delta == 0x10:
            pic = _decode_intra(gb, w, h)
            kind = "intra"
        else:
            pic = _decode_inter(gb, w, h, prev)
            kind = "inter"
        prev = pic
        rgb = b"".join(bytes(pal[v]) for v in pic)
        frames.append({"ok": True, "kind": kind, "crc32": "%08x" % zlib.crc32(rgb)})
    return {"width": w, "height": h, "frames": frames}
