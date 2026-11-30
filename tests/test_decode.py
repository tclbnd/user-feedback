import os
import struct
import unittest
import zlib

from icokit.ico import IcoError, dib, parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pad4(n):
    return (n + 3) & ~3


def pack_color(bpp, w, rows_topdown):
    """Pack logical (top-to-bottom) index rows the way a DIB stores them."""
    out = bytearray()
    for row in reversed(rows_topdown):  # DIB colour plane is bottom-up
        if bpp == 1:
            buf = bytearray(pad4((w + 7) // 8))
            for x, v in enumerate(row):
                if v:
                    buf[x >> 3] |= 1 << (7 - (x & 7))
        elif bpp == 4:
            buf = bytearray(pad4((w + 1) // 2))
            for x, v in enumerate(row):
                if x % 2 == 0:
                    buf[x >> 1] |= (v & 0xF) << 4
                else:
                    buf[x >> 1] |= v & 0xF
        elif bpp == 8:
            buf = bytearray(pad4(w))
            for x, v in enumerate(row):
                buf[x] = v
        elif bpp == 24:
            buf = bytearray(pad4(3 * w))
            for x, (r, g, b) in enumerate(row):
                buf[3 * x:3 * x + 3] = bytes((b, g, r))
        elif bpp == 32:
            buf = bytearray(pad4(4 * w))
            for x, (r, g, b, a) in enumerate(row):
                buf[4 * x:4 * x + 4] = bytes((b, g, r, a))
        out += buf
    return bytes(out)


def pack_mask(w, mask_topdown):
    out = bytearray()
    for row in reversed(mask_topdown):  # mask plane is bottom-up too
        buf = bytearray(pad4((w + 7) // 8))
        for x, transparent in enumerate(row):
            if transparent:
                buf[x >> 3] |= 1 << (7 - (x & 7))
        out += buf
    return bytes(out)


def build(kind, w, h, bpp, color_rows, mask_rows, palette=None, hotspot=(0, 0),
          include_mask=True):
    n = 1 << bpp if bpp <= 8 else 0
    if palette is None and n:
        palette = [((k * 37) & 255, (k * 71) & 255, (k * 113) & 255) for k in range(n)]
    if palette and n:
        palette = list(palette) + [(0, 0, 0)] * (n - len(palette))
    pal = b"".join(bytes((b, g, r, 0)) for r, g, b in (palette or ()))
    hdr = struct.pack("<IiiHHIIiiII", 40, w, 2 * h, 1, bpp, 0, 0, 0, 0, 0, n)
    body = hdr + pal + pack_color(bpp, w, color_rows)
    if include_mask and bpp != 32:
        body += pack_mask(w, mask_rows)
    entry = struct.pack("<BBBBHHII", w if w < 256 else 0, h if h < 256 else 0,
                        n & 0xFF, 0, hotspot[0], hotspot[1], len(body), 6 + 16)
    return struct.pack("<HHH", 0, kind, 1) + entry + body


def px(rows, y, x):
    return tuple(rows[y][4 * x:4 * x + 4])


def reference_rgba(data, off, size):
    """Independent, spec-straight re-implementation used for cross-checking dib()."""
    hs, w, h2, planes, bpp, comp, _, _, _, used, _ = struct.unpack_from(
        "<IiiHHIIiiII", data, off)
    h = h2 // 2
    p = off + hs
    pal = []
    if bpp <= 8:
        n = used or 1 << bpp
        pal = [tuple(data[p + 4 * k + j] for j in (2, 1, 0)) for k in range(n)]
        p += 4 * n
    xr, mr = pad4((w * bpp + 7) // 8), pad4((w + 7) // 8)
    cp, mp = p, p + xr * h
    out = []
    for y in range(h):
        sy = h - 1 - y
        row = bytearray()
        for x in range(w):
            if bpp == 32:
                b, g, r, a = data[cp + sy * xr + 4 * x:][:4]
            elif bpp == 24:
                b, g, r = data[cp + sy * xr + 3 * x:][:3]
                a = 255
            else:
                bit = x * bpp
                idx = (data[cp + sy * xr + bit // 8] >> (8 - (bit & 7) - bpp)) \
                    & ((1 << bpp) - 1)
                r, g, b = pal[idx]
                a = 255
            if bpp != 32:
                transparent = (data[mp + sy * mr + x // 8] >> (7 - x % 8)) & 1
                if transparent:
                    a = 0
            row += bytes((r, g, b, a))
        out.append(bytes(row))
    return w, h, bpp, out


class CursorTests(unittest.TestCase):
    def test_cursor_type_and_hotspot(self):
        data = build(2, 4, 4, 1, [[0] * 4 for _ in range(4)],
                     [[False] * 4 for _ in range(4)],
                     palette=[(0, 0, 0), (255, 255, 255)], hotspot=(2, 3))
        out = parse(data)
        self.assertEqual(out["type"], "cursor")
        img = out["images"][0]
        self.assertEqual(img["hotspot"], [2, 3])
        self.assertEqual(img["bits"], 1)

    def test_icon_has_no_hotspot(self):
        data = build(1, 4, 4, 8, [[0] * 4 for _ in range(4)],
                     [[False] * 4 for _ in range(4)])
        out = parse(data)
        self.assertEqual(out["type"], "icon")
        self.assertNotIn("hotspot", out["images"][0])

    def test_png_cursor_keeps_hotspot(self):
        # Minimal 1x1 RGBA PNG.
        sig = b"\x89PNG\r\n\x1a\n"

        def chunk(tag, payload):
            return (struct.pack(">I", len(payload)) + tag + payload
                    + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

        ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
        idat = zlib.compress(b"\x00\x12\x34\x56\xff")
        png = sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
        entry = struct.pack("<BBBBHHII", 1, 1, 0, 0, 7, 9, len(png), 22)
        data = struct.pack("<HHH", 0, 2, 1) + entry + png
        img = parse(data)["images"][0]
        self.assertEqual(img["format"], "png")
        self.assertEqual(img["hotspot"], [7, 9])
        self.assertEqual((img["width"], img["height"]), (1, 1))


class TransparencyTests(unittest.TestCase):
    def test_and_mask_sets_alpha(self):
        palette = [(0, 0, 0), (10, 10, 10), (20, 20, 20), (30, 30, 30), (40, 40, 40)]
        data = build(1, 2, 2, 8, [[1, 2], [3, 4]],
                     [[True, False], [False, True]], palette=palette)
        w, h, bpp, rows = dib(data, 22, len(data) - 22)
        self.assertEqual(px(rows, 0, 0)[3], 0)      # top-left transparent
        self.assertEqual(px(rows, 0, 1), (20, 20, 20, 255))
        self.assertEqual(px(rows, 1, 0), (30, 30, 30, 255))
        self.assertEqual(px(rows, 1, 1)[3], 0)      # bottom-right transparent
        self.assertEqual(parse(data)["images"][0]["transparent"], 2)

    def test_monochrome_cursor_colors_and_mask(self):
        palette = [(0, 0, 0), (255, 255, 255)]
        data = build(2, 4, 2, 1,
                     [[1, 1, 0, 0], [0, 0, 0, 0]],
                     [[True, False, False, True], [False] * 4],
                     palette=palette, hotspot=(1, 1))
        w, h, bpp, rows = dib(data, 22, len(data) - 22)
        self.assertEqual(px(rows, 0, 0)[3], 0)                  # masked out
        self.assertEqual(px(rows, 0, 1), (255, 255, 255, 255))  # white, opaque
        self.assertEqual(px(rows, 0, 2), (0, 0, 0, 255))        # black, opaque
        self.assertEqual(px(rows, 0, 3)[3], 0)                  # masked out
        self.assertEqual(parse(data)["images"][0]["hotspot"], [1, 1])

    def test_32bpp_keeps_per_pixel_alpha_without_mask(self):
        rows = [[(1, 2, 3, 200), (4, 5, 6, 0)]]
        data = build(1, 2, 1, 32, rows, [], include_mask=False)
        w, h, bpp, out = dib(data, 22, len(data) - 22)
        self.assertEqual(px(out, 0, 0), (1, 2, 3, 200))
        self.assertEqual(px(out, 0, 1), (4, 5, 6, 0))
        self.assertEqual(parse(data)["images"][0]["transparent"], 1)

    def test_truncated_mask_is_an_error(self):
        data = build(1, 8, 8, 8, [[0] * 8 for _ in range(8)],
                     [[False] * 8 for _ in range(8)])
        cut = data[:-4]  # drop the last mask row
        # Shrink the directory size field so the entry itself stays consistent.
        size = struct.unpack_from("<I", cut, 6 + 8)[0] - 4
        cut = cut[:6 + 8] + struct.pack("<I", size) + cut[6 + 12:]
        with self.assertRaises(IcoError):
            parse(cut)


class OrientationTests(unittest.TestCase):
    def test_rows_emitted_top_to_bottom(self):
        palette = [(10, 10, 10), (20, 20, 20), (30, 30, 30), (40, 40, 40)]
        data = build(1, 2, 2, 8, [[0, 1], [2, 3]],
                     [[False] * 2, [False] * 2], palette=palette)
        w, h, bpp, rows = dib(data, 22, len(data) - 22)
        self.assertEqual(px(rows, 0, 0)[:3], (10, 10, 10))
        self.assertEqual(px(rows, 0, 1)[:3], (20, 20, 20))
        self.assertEqual(px(rows, 1, 0)[:3], (30, 30, 30))
        self.assertEqual(px(rows, 1, 1)[:3], (40, 40, 40))

    def test_mask_rows_also_flipped(self):
        # Only the logical top row is transparent.
        data = build(1, 2, 2, 8, [[0, 0], [0, 0]],
                     [[True, True], [False, False]])
        w, h, bpp, rows = dib(data, 22, len(data) - 22)
        self.assertEqual([px(rows, 0, x)[3] for x in range(2)], [0, 0])
        self.assertEqual([px(rows, 1, x)[3] for x in range(2)], [255, 255])


class PackedPixelTests(unittest.TestCase):
    def test_4bpp_left_pixel_uses_high_nibble(self):
        palette = [(0, 0, 0)] * 16
        palette[10] = (100, 10, 10)
        palette[11] = (11, 110, 11)
        # One packed byte 0xAB: left pixel must be index 10, right pixel index 11.
        data = build(1, 2, 1, 4, [[10, 11]], [[False, False]], palette=palette)
        w, h, bpp, rows = dib(data, 22, len(data) - 22)
        self.assertEqual(px(rows, 0, 0), (100, 10, 10, 255))
        self.assertEqual(px(rows, 0, 1), (11, 110, 11, 255))

    def test_1bpp_left_pixel_uses_high_bit(self):
        palette = [(0, 0, 0), (255, 255, 255)]
        data = build(1, 8, 1, 1, [[1, 0, 1, 0, 1, 0, 1, 0]],
                     [[False] * 8], palette=palette)
        w, h, bpp, rows = dib(data, 22, len(data) - 22)
        self.assertEqual([px(rows, 0, x)[0] for x in range(8)],
                         [255, 0, 255, 0, 255, 0, 255, 0])

    def test_24bpp_row_padding(self):
        # Width 3 -> 9 colour bytes per row padded to 12.
        rows = [[(1, 2, 3), (4, 5, 6), (7, 8, 9)],
                [(10, 11, 12), (13, 14, 15), (16, 17, 18)]]
        data = build(1, 3, 2, 24, rows, [[False] * 3, [False] * 3])
        w, h, bpp, out = dib(data, 22, len(data) - 22)
        self.assertEqual(px(out, 0, 0), (1, 2, 3, 255))
        self.assertEqual(px(out, 1, 2), (16, 17, 18, 255))


class ExampleFileTests(unittest.TestCase):
    def test_sword_cursor(self):
        data = read_example("examples/sword.cur")
        out = parse(data)
        self.assertEqual(out["type"], "cursor")
        img = out["images"][0]
        self.assertEqual((img["width"], img["height"]), (32, 32))
        self.assertEqual(img["hotspot"], [2, 2])
        self.assertEqual(img["format"], "bmp")
        self.assertEqual(img["bits"], 1)
        self.assertGreater(img["transparent"], 0)
        w, h, bpp, rows = dib(data, 22, img_size(data))
        self.assertEqual(reference_rgba(data, 22, img_size(data))[3], rows)
        # Pointer tip at the top-left: white core with black outline, everything
        # to the right transparent; the hotspot (2,2) lands on that tip.
        self.assertEqual(px(rows, 0, 0), (255, 255, 255, 255))
        self.assertEqual(px(rows, 0, 1), (255, 255, 255, 255))
        self.assertEqual(px(rows, 0, 2), (0, 0, 0, 255))
        self.assertEqual(px(rows, 0, 3)[3], 0)
        self.assertEqual(px(rows, 31, 29), (0, 0, 0, 255))
        self.assertEqual(sum(1 for r in rows for x in range(w) if r[4 * x + 3] == 0), 870)

    def test_game_ico_entries(self):
        data = read_example("examples/game.ico")
        out = parse(data)
        self.assertEqual(out["type"], "icon")
        imgs = out["images"]
        self.assertEqual([(i["width"], i["height"], i["format"]) for i in imgs],
                         [(32, 32, "bmp"), (16, 16, "bmp"), (64, 64, "png")])
        self.assertEqual([i["bits"] for i in imgs[:2]], [4, 8])
        self.assertIsNone(imgs[2]["crc32"])
        self.assertEqual(imgs[0]["transparent"], 315)
        self.assertEqual(imgs[1]["transparent"], 79)

    def test_bmp_entries_match_reference_decoder(self):
        for name, entries in (("examples/game.ico", (0, 1)),
                              ("examples/sword.cur", (0,))):
            data = read_example(name)
            for k in entries:
                size, off = struct.unpack_from("<II", data, 6 + 16 * k + 8)
                w, h, bpp, rows = dib(data, off, size)
                rw, rh, rb, ref = reference_rgba(data, off, size)
                self.assertEqual((rw, rh, rb), (w, h, bpp))
                self.assertEqual(ref, rows, name)


def img_size(data):
    return struct.unpack_from("<I", data, 6 + 8)[0]


def read_example(name):
    with open(os.path.join(ROOT, name), "rb") as fh:
        return fh.read()


if __name__ == "__main__":
    unittest.main()
