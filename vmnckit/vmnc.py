"""VMware Screen Codec (VMNC) video streams (.vmnc): raw, hextile and cursor overlays."""
import struct
import zlib

MAGIC = b"VMNCSEQ\0"

MAGIC_WMVd = 0x574D5664
MAGIC_WMVe = 0x574D5665
MAGIC_WMVf = 0x574D5666
MAGIC_WMVg = 0x574D5667
MAGIC_WMVh = 0x574D5668
MAGIC_WMVi = 0x574D5669
MAGIC_WMVj = 0x574D566A

HT_RAW = 1
HT_BKG = 2
HT_FG = 4
HT_SUB = 8
HT_CLR = 16


class VmncError(ValueError):
    pass


class Reader:
    def __init__(self, data):
        self.d = data
        self.p = 0

    def left(self):
        return len(self.d) - self.p

    def skip(self, n):
        self.p = min(len(self.d), self.p + n)

    def u8(self):
        if self.p >= len(self.d):
            return 0
        v = self.d[self.p]
        self.p += 1
        return v

    def be16(self):
        return (self.u8() << 8) | self.u8()

    def le16(self):
        return self.u8() | (self.u8() << 8)

    def be32(self):
        return (self.be16() << 16) | self.be16()

    def le32(self):
        return self.le16() | (self.le16() << 16)

    def pixel(self, bpp_bytes, be):
        if bpp_bytes == 1:
            return self.u8()
        if bpp_bytes == 2:
            return self.le16()
        return self.le32()


class Decoder:
    def __init__(self, w, h, bpp, pal):
        self.w, self.h, self.bpp = w, h, bpp
        self.bpp2 = bpp // 8
        self.bigendian = 0
        self.pal = pal
        self.pic = [0] * (w * h)
        self.cur_w = self.cur_h = 0
        self.cur_x = self.cur_y = 0
        self.cur_hx = self.cur_hy = 0
        self.curbits = None
        self.curmask = None

    def _paint_rect(self, dx, dy, rw, rh, color):
        w = self.w
        pic = self.pic
        for y in range(dy, dy + rh):
            row = y * w + dx
            for x in range(rw):
                pic[row + x] = color

    def _paint_raw(self, dx, dy, rw, rh, gb):
        w = self.w
        pic = self.pic
        for y in range(dy, dy + rh):
            row = y * w + dx
            for x in range(rw):
                pic[row + x] = gb.pixel(self.bpp2, self.bigendian)

    def _decode_hextile(self, dx, dy, rw, rh, gb):
        bpp = self.bpp2
        for j in range(0, rh, 16):
            bh = min(16, rh - j)
            for i in range(0, rw, 16):
                if gb.left() <= 0:
                    raise VmncError("premature end of hextile data")
                bw = min(16, rw - i)
                bg = fg = 0
                flags = gb.u8()
                if flags & HT_RAW:
                    if gb.left() < bw * bh * bpp:
                        raise VmncError("premature end of raw tile")
                    self._paint_raw(dx + i, dy + j, bw, bh, gb)
                else:
                    if flags & HT_BKG:
                        bg = gb.pixel(bpp, self.bigendian)
                    if flags & HT_FG:
                        fg = gb.pixel(bpp, self.bigendian)
                    rects = gb.u8() if (flags & HT_SUB) else 0
                    colored = bool(flags & HT_CLR)
                    self._paint_rect(dx + i, dy + j, bw, bh, bg)
                    if gb.left() < rects * ((bpp if colored else 0) + 2):
                        raise VmncError("premature end of hextile subrects")
                    for _ in range(rects):
                        if colored:
                            fg = gb.pixel(bpp, self.bigendian)
                        xy = gb.u8()
                        wh = gb.u8()
                        rx = xy >> 4
                        ry = xy & 0xF
                        sw = wh >> 4
                        sh = wh & 0xF
                        if rx + sw > rw - i or ry + sh > rh - j:
                            raise VmncError("subrect outside tile")
                        self._paint_rect(dx + i + rx, dy + j + ry, sw, sh, fg)

    def _apply_cursor(self):
        if self.curbits is None:
            return
        cw = min(self.cur_w, self.w - self.cur_x)
        ch = min(self.cur_h, self.h - self.cur_y)
        cx, cy = self.cur_x, self.cur_y
        if cx < 0:
            cw += cx
            cx = 0
        if cy < 0:
            ch += cy
            cy = 0
        if cw > 0 and ch > 0:
            for j in range(ch):
                dst = (cy + j) * self.w + cx
                srow = j * self.cur_w
                for i in range(cw):
                    self.pic[dst + i] = (self.pic[dst + i] & self.curbits[srow + i]) | self.curmask[srow + i]

    def to_rgb(self):
        bpp = self.bpp
        if bpp == 8:
            pal = self.pal
            return b"".join(bytes(pal[v & 0xFF]) for v in self.pic)
        out = bytearray(self.w * self.h * 3)
        if bpp == 16:
            for i, v in enumerate(self.pic):
                r = (v >> 10) & 0x1F
                g = (v >> 5) & 0x1F
                b = v & 0x1F
                out[3 * i] = (r << 3) | (r >> 2)
                out[3 * i + 1] = (g << 3) | (g >> 2)
                out[3 * i + 2] = (b << 3) | (b >> 2)
            return bytes(out)
        for i, v in enumerate(self.pic):
            out[3 * i] = (v >> 16) & 0xFF
            out[3 * i + 1] = (v >> 8) & 0xFF
            out[3 * i + 2] = v & 0xFF
        return bytes(out)

    def frame(self, pkt):
        if len(pkt) < 4:
            raise VmncError("frame packet too short")
        gb = Reader(pkt)
        gb.skip(2)
        chunks = gb.be16()
        if 12 * chunks > gb.left():
            raise VmncError("chunk count exceeds packet size")
        while chunks > 0:
            chunks -= 1
            if gb.left() < 12:
                raise VmncError("truncated chunk header")
            dx = gb.be16()
            dy = gb.be16()
            rw = gb.be16()
            rh = gb.be16()
            enc = gb.be32()
            if dx + rw > self.w or dy + rh > self.h:
                raise VmncError("rectangle outside picture")
            if enc == MAGIC_WMVd:
                if gb.left() < 2 + rw * rh * self.bpp2 * 2:
                    raise VmncError("truncated cursor data")
                gb.skip(2)
                self.cur_w, self.cur_h = rw, rh
                self.cur_hx, self.cur_hy = dx, dy
                cnt = rw * rh
                self.curbits = [gb.pixel(self.bpp2, self.bigendian) for _ in range(cnt)]
                self.curmask = [gb.pixel(self.bpp2, self.bigendian) for _ in range(cnt)]
            elif enc == MAGIC_WMVe:
                gb.skip(2)
            elif enc == MAGIC_WMVf:
                self.cur_x = dx
                self.cur_y = dy
            elif enc == MAGIC_WMVg:
                gb.skip(10)
            elif enc == MAGIC_WMVh:
                gb.skip(4)
            elif enc == MAGIC_WMVi:
                if gb.left() < 16:
                    raise VmncError("truncated WMVi block")
                gb.skip(16)
            elif enc == MAGIC_WMVj:
                gb.skip(2)
            elif enc == 0:
                if gb.left() < rw * rh * self.bpp2:
                    raise VmncError("truncated raw rectangle")
                self._paint_raw(dx, dy, rw, rh, gb)
            elif enc == 5:
                self._decode_hextile(dx, dy, rw, rh, gb)
            else:
                break
        self._apply_cursor()
        return "%08x" % zlib.crc32(self.to_rgb())


def parse(data):
    if len(data) < 16 or data[:8] != MAGIC:
        raise VmncError("not a VMNC stream")
    w, h, bpp, _res, count = struct.unpack_from("<HHBBH", data, 8)
    if not w or not h or bpp not in (8, 16, 32):
        raise VmncError("invalid dimensions or depth")
    pos = 16
    pal = [(0, 0, 0)] * 256
    if bpp == 8:
        if len(data) < pos + 768:
            raise VmncError("palette is truncated")
        pal = [(data[pos + 3 * i], data[pos + 3 * i + 1], data[pos + 3 * i + 2]) for i in range(256)]
        pos += 768
    dec = Decoder(w, h, bpp, pal)
    frames = []
    for _ in range(count):
        if pos + 4 > len(data):
            raise VmncError("frame table is truncated")
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if pos + n > len(data):
            raise VmncError("frame payload is truncated")
        pkt = data[pos:pos + n]
        pos += n
        try:
            crc = dec.frame(pkt)
            frames.append({"ok": True, "crc32": crc})
        except VmncError:
            frames.append({"ok": False, "crc32": None})
    return {"width": w, "height": h, "bpp": bpp, "frames": frames}
