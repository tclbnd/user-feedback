import struct
import unittest

from m7kit.frame import M7Error, parse, render

W, H = 256, 224


def snapshot(sel=0, a=0x100, b=0, c=0, d=0x100, x=0, y=0, h=0, v=0, vram=b""):
    return (b"SNESM7\0\0"
            + struct.pack("<B8H", sel, a, b, c, d, x, y, h, v)
            + struct.pack("<I", len(vram)) + vram)


def vram_with(tile_pixels, map_values):
    """Build Mode 7 VRAM: tile data at word 0x4000, map at word 0."""
    vram = bytearray(0x10000)
    for tile, rows in tile_pixels.items():
        for ry, row in enumerate(rows):
            for rx, pal in enumerate(row):
                word = (0x4000 + (tile << 5)
                        + ((ry & 7) << 1) + (rx >> 2 & 1)
                        + ((rx & 1) << 4))
                vram[word * 2] = pal
    for word, tile in map_values.items():
        vram[word * 2] = tile       # tile number in the low byte of the word
    return bytes(vram)


# 8x8 tile 1: every even-column pixel is 5, every odd-column pixel is 6
TILE1 = [[5 if (rx % 2 == 0) else 6 for rx in range(8)] for _ in range(8)]
# tile 2: solid palette 7
TILE2 = [[7] * 8 for _ in range(8)]
# tile 0 stays empty (all zero)


class BasicTests(unittest.TestCase):
    def test_empty_vram(self):
        data = b"SNESM7\0\0" + struct.pack("<B4H4H", 0, 0x100, 0, 0, 0x100, 0, 0, 0, 0) + struct.pack("<I", 0)
        out = parse(data)
        self.assertEqual(out["opaque"], 0)
        self.assertEqual(out["matrix"][0], "1.0000")

    def test_not_a_snapshot(self):
        with self.assertRaises(M7Error):
            parse(b"SNESM8\0\0" + bytes(21))

    def test_identity_renders_tile_data_at_0x8000(self):
        # Whole map points at tile 1; identity matrix places map (0,0) at
        # screen (0,0), so the two pixel planes must read correctly.
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        img = render(0, 0x100, 0, 0, 0x100, 0, 0, 0, 0, vram)
        at = lambda sx, sy: img[sy * W + sx]
        self.assertEqual(at(0, 0), 5)    # even column -> low byte of word
        self.assertEqual(at(1, 0), 6)    # odd column -> high byte of word
        self.assertEqual(at(7, 7), 6)
        self.assertEqual(img.count(5), W * H // 2)
        self.assertEqual(img.count(6), W * H // 2)

    def test_tile_index_is_low_byte_of_map_word(self):
        # A nonzero high byte in a map word is a decoy and must be ignored:
        # the tile number is taken from the low byte only.
        vram = bytearray(vram_with({1: TILE1, 2: TILE2}, {w: 1 for w in range(0x4000)}))
        vram[1] = 2                          # high byte of map word 0 -> must not select tile 2
        img = render(0, 0x100, 0, 0, 0x100, 0, 0, 0, 0, bytes(vram))
        self.assertNotIn(7, set(img))        # tile 2 never selected
        self.assertEqual(img[0], 5)

    def test_tile_map_indexing(self):
        # Map cell (tx=1, ty=0) covers map pixels x in 8..15; point it at tile 2.
        vram = bytearray(vram_with({1: TILE1, 2: TILE2}, {w: 1 for w in range(0x4000)}))
        vram[2] = 2                          # map word 1 (tx=1, ty=0), low byte
        img = render(0, 0x100, 0, 0, 0x100, 0, 0, 0, 0, bytes(vram))
        self.assertEqual(img[0 * W + 8], 7)  # first pixel of tile 2
        self.assertEqual(img[0 * W + 7], 6)  # last pixel of tile 1

    def test_scroll_offsets_map(self):
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        # Scrolling +1,+1 shifts the map under the screen.
        img = render(0, 0x100, 0, 0, 0x100, 0, 0, 1, 1, vram)
        at = lambda sx, sy: img[sy * W + sx]
        self.assertEqual(at(0, 0), 6)          # map pixel (1,1): odd column
        self.assertEqual(at(1, 0), 5)          # map pixel (2,1): even column

    def test_signed_center_and_scroll(self):
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        # 13-bit two's complement: 0x1FFF = -1.
        img = render(0, 0x100, 0, 0, 0x100, 0x1FFF, 0x1FFF, 0, 0, vram)
        self.assertEqual(img[0], 5)            # center (-1,-1): map col -1 is even
        data = snapshot(x=0x1FF0, y=0x1FE0, h=0x1F00, v=0x1F40)
        out = parse(data)
        self.assertEqual(out["center"], [-16, -32])
        self.assertEqual(out["scroll"], [-256, -192])

    def test_scroll_center_wraps_11_bit(self):
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        # hofs - cx = 2048 wraps to 0 in 11-bit hardware arithmetic,
        # so the frame must equal the zero-offset identity frame.
        ref = render(0, 0x100, 0, 0, 0x100, 0, 0, 0, 0, vram)
        img = render(0, 0x100, 0, 0, 0x100, 0, 0, 2048, 0, vram)
        self.assertEqual(img, ref)
        img2 = render(0, 0x100, 0, 0, 0x100, 4096, 0, 0, 0, vram)
        self.assertEqual(img2, ref)

    def test_horizontal_flip(self):
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        img = render(0x01, 0x100, 0, 0, 0x100, 0, 0, 0, 0, vram)
        # Screen x maps to reversed column 255-x: parity of the map column
        # is inverted, so the top-left pixel takes the odd-column value.
        self.assertEqual(img[0], 6)
        self.assertEqual(img[1], 5)
        self.assertEqual(img[255], 5)

    def test_vertical_flip_uses_224_lines(self):
        # Tile 1: row 0 is palette 7, rows 1..7 are palette 3.
        vram = vram_with({1: [[7 if (ry == 0) else 3 for rx in range(8)] for ry in range(8)]},
                         {w: 1 for w in range(0x4000)})
        img = render(0x02, 0x100, 0, 0, 0x100, 0, 0, 0, 0, vram)
        at = lambda sx, sy: img[sy * W + sx]
        # With the correct 223-line reversal map row 0 reaches the last line.
        self.assertEqual(at(0, 223), 7)
        self.assertEqual(at(0, 222), 3)        # map row 1 (tile row 1)
        self.assertEqual(at(0, 0), 3)          # map row 223 (tile row 7)

    def test_flip_bits_are_not_swapped(self):
        out = parse(snapshot(sel=0x01))
        self.assertTrue(out["hflip"])
        self.assertFalse(out["vflip"])
        out = parse(snapshot(sel=0x02))
        self.assertFalse(out["hflip"])
        self.assertTrue(out["vflip"])

    def test_outside_map_transparent(self):
        # Scroll the whole 256-wide screen past the 1024-map edge so every
        # sampled map coordinate is outside the map.
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        img = render(0x80, 0x100, 0, 0, 0x100, 0, 0, 2000, 0, vram)
        self.assertEqual(set(img), {0})

    def test_outside_map_tile0(self):
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        img = render(0xC0, 0x100, 0, 0, 0x100, 0, 0, 2000, 0, vram)
        # Tile 0 data is blank too, so this stays zero; the important check
        # is that transparent mode and tile0 mode differ when tile 0 has art.
        self.assertEqual(set(img), {0})
        vram2 = bytearray(vram)
        for ry in range(8):
            for rx in range(8):
                word = (0x4000 + (0 << 5)
                        + ((ry & 7) << 1) + (rx >> 2 & 1)
                        + ((rx & 1) << 4))
                vram2[word * 2] = 9
        img_tile0 = render(0xC0, 0x100, 0, 0, 0x100, 0, 0, 2000, 0, bytes(vram2))
        img_trans = render(0x80, 0x100, 0, 0, 0x100, 0, 0, 2000, 0, bytes(vram2))
        self.assertEqual(set(img_tile0), {9})
        self.assertEqual(set(img_trans), {0})

    def test_wrap_mode_repeats_map(self):
        # Scrolling far pushes sampled coordinates past the 1024-map edge.
        # In wrap mode they wrap back into the map and find tile art; in
        # transparent mode the same pixels read as palette 0.
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        kw = dict(a=0x100, b=0, c=0, d=0x100, cx=0, cy=0, hofs=900, vofs=0, vram=vram)
        wrap = render(0x00, **kw)
        transparent = render(0x80, **kw)
        # Wrap keeps finding map art everywhere; transparent mode clears the
        # pixels whose coordinates fall outside the 1024 x 1024 map.
        self.assertEqual(wrap.count(0), 0)
        self.assertGreater(transparent.count(0), 0)
        self.assertGreater(wrap.count(5) + wrap.count(6), transparent.count(5) + transparent.count(6))
        # Identity (no out-of-range coordinates) only ever yields tile 1.
        identity = render(0x00, 0x100, 0, 0, 0x100, 0, 0, 0, 0, vram)
        self.assertEqual(set(identity), {5, 6})

    def test_truncated_vram_reads_zero(self):
        vram = vram_with({1: TILE1}, {0: 1})
        img = render(0, 0x100, 0, 0, 0x100, 0, 0, 0, 0, vram[:0x100])
        self.assertEqual(img[0], 0)         # tile data beyond snapshot reads 0

    def test_negative_matrix_coefficients(self):
        vram = vram_with({1: TILE1}, {w: 1 for w in range(0x4000)})
        # Horizontal mirror via A = -1.0 (0xFF00): screen x maps to -x.
        img = render(0, 0xFF00, 0, 0, 0x100, 0, 0, 0, 0, vram)
        self.assertEqual(img[0], 5)         # map column 0 (even) at screen 0


if __name__ == "__main__":
    unittest.main()

