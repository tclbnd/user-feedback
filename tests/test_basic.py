import struct
import unittest

from icokit.ico import IcoError, dib, parse


def _row4(nbytes):
    return (nbytes + 3) & ~3


def icon_8bit(w, h):
    hdr = struct.pack("<IiiHHIIiiII", 40, w, 2 * h, 1, 8, 0, 0, 0, 0, 0, 0)
    img = hdr + bytes(1024) + bytes(w * h) + bytes(((w + 31) // 32) * 4 * h)
    return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", w, h, 0, 0, 1, 8, len(img), 22) + img


def make_dib(w, h, bpp, indices, transparent, palette=None):
    """Build an icon DIB: palette, bottom-up packed pixels, bottom-up AND mask."""
    ncol = 1 << bpp if bpp <= 8 else 0
    hdr = struct.pack("<IiiHHIIiiII", 40, w, 2 * h, 1, bpp, 0, 0, 0, 0, ncol, 0)
    pal = bytearray()
    if palette:
        for r, g, b in palette:
            pal += bytes((b, g, r, 0))
        pal += bytes(4 * ncol - len(pal))
    xr = _row4((w * bpp + 7) // 8)
    pixels = bytearray(xr * h)
    for y in range(h):
        src = (h - 1 - y) * xr  # DIB stores the bottom row first
        for x, value in enumerate(indices[y]):
            if bpp == 32:
                r, g, b, a = value
                pixels[src + 4 * x:src + 4 * x + 4] = bytes((b, g, r, a))
            elif bpp == 24:
                r, g, b = value
                pixels[src + 3 * x:src + 3 * x + 3] = bytes((b, g, r))
            else:
                bit = x * bpp  # high-bit-first packing, as Windows writes it
                pixels[src + (bit >> 3)] |= value << (8 - (bit & 7) - bpp)
    mr = _row4((w + 7) // 8)
    mask = bytearray(mr * h)
    for y in range(h):
        src = (h - 1 - y) * mr
        for x, is_transparent in enumerate(transparent[y]):
            if is_transparent:
                mask[src + (x >> 3)] |= 1 << (7 - (x & 7))
    return hdr + bytes(pal) + bytes(pixels) + (bytes(mask) if bpp != 32 else b"")


def wrap(kind, entries):
    directory = struct.pack("<HHH", 0, kind, len(entries))
    body = b""
    table = b""
    offset = 6 + 16 * len(entries)
    for w, h, word1, word2, blob in entries:
        table += struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, word1, word2, len(blob), offset)
        body += blob
        offset += len(blob)
    return directory + table + body


PAL16 = [(k * 16, 255 - k * 16, k * 8) for k in range(16)]


def rgba(rows, x, y):
    return tuple(rows[y][4 * x:4 * x + 4])


class BasicTests(unittest.TestCase):
    def test_single_icon(self):
        out = parse(icon_8bit(32, 32))
        self.assertEqual(out["type"], "icon")
        self.assertEqual(out["images"][0]["bits"], 8)

    def test_not_an_icon(self):
        with self.assertRaises(IcoError):
            parse(b"\x00\x00\x05\x00\x01\x00" + bytes(40))

    def test_cursor_is_supported_with_hotspot(self):
        blob = make_dib(8, 8, 1, [[0] * 8 for _ in range(8)],
                        [[False] * 8 for _ in range(8)], [(0, 0, 0), (255, 255, 255)])
        out = parse(wrap(2, [(8, 8, 3, 5, blob)]))
        self.assertEqual(out["type"], "cursor")
        self.assertEqual(out["images"][0]["hotspot"], [3, 5])
        self.assertEqual(out["images"][0]["format"], "bmp")

    def test_and_mask_makes_pixels_transparent(self):
        w, h = 16, 16
        blob = make_dib(w, h, 8, [[0] * w for _ in range(h)],
                        [[(x < 4) for x in range(w)] for _ in range(h)],
                        [(10, 20, 30)] + [(0, 0, 0)] * 255)
        w2, h2, _, rows = dib(blob, 0, len(blob))
        self.assertTrue(all(rgba(rows, x, y)[3] == 0 for y in range(h2) for x in range(4)))
        self.assertTrue(all(rgba(rows, x, y)[3] == 255 for y in range(h2) for x in range(4, w2)))
        self.assertEqual(parse(wrap(1, [(w, h, 1, 8, blob)]))["images"][0]["transparent"], 4 * h)

    def test_rows_are_flipped_top_to_bottom(self):
        # Top row is index 1, bottom row index 2; DIB stores them reversed.
        blob = make_dib(4, 2, 8, [[1, 1, 1, 1], [2, 2, 2, 2]],
                        [[False] * 4, [False] * 4],
                        [(0, 0, 0), (11, 22, 33), (44, 55, 66)] + [(0, 0, 0)] * 253)
        _, _, _, rows = dib(blob, 0, len(blob))
        self.assertEqual(rgba(rows, 0, 0)[:3], (11, 22, 33))
        self.assertEqual(rgba(rows, 0, 1)[:3], (44, 55, 66))

    def test_4bpp_nibbles_are_high_first_and_rows_padded(self):
        # 13 pixels wide -> 7 bytes per row padded to 8; adjacent nibbles differ.
        w, h = 13, 3
        indices = [[(x + y) % 16 for x in range(w)] for y in range(h)]
        transparent = [[x == 0 for x in range(w)] for _ in range(h)]
        blob = make_dib(w, h, 4, indices, transparent, PAL16)
        gw, gh, bpp, rows = dib(blob, 0, len(blob))
        self.assertEqual((gw, gh, bpp), (w, h, 4))
        for y in range(h):
            for x in range(w):
                r, g, b, a = rgba(rows, x, y)
                self.assertEqual((r, g, b), PAL16[indices[y][x]])
                self.assertEqual(a, 0 if x == 0 else 255)

    def test_every_bit_depth_round_trips(self):
        for bpp, palette in ((1, [(0, 0, 0), (255, 255, 255)]),
                             (8, [(k, 255 - k, k % 2) for k in range(256)])):
            n = 1 << bpp
            w, h = 11, 5
            indices = [[(x * 3 + y) % n for x in range(w)] for y in range(h)]
            transparent = [[(x + y) % 3 == 0 for x in range(w)] for y in range(h)]
            blob = make_dib(w, h, bpp, indices, transparent, palette)
            _, _, _, rows = dib(blob, 0, len(blob))
            for y in range(h):
                for x in range(w):
                    r, g, b, a = rgba(rows, x, y)
                    self.assertEqual((r, g, b), palette[indices[y][x]])
                    self.assertEqual(a, 0 if transparent[y][x] else 255)

    def test_32bpp_uses_alpha_channel(self):
        w, h = 4, 4
        indices = [[(x * 40, y * 40, 99, 0 if (x + y) % 2 else 255) for x in range(w)] for y in range(h)]
        blob = make_dib(w, h, 32, indices, [[False] * w for _ in range(h)])
        _, _, _, rows = dib(blob, 0, len(blob))
        for y in range(h):
            for x in range(w):
                self.assertEqual(rgba(rows, x, y), indices[y][x])


if __name__ == "__main__":
    unittest.main()
