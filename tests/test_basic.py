import unittest
import zlib

from avskit.avs import AvsError, Decoder, parse


def movie(frames):
    return b"AVSMOVIE" + len(frames).to_bytes(2, "little") + b"".join(len(f).to_bytes(4, "little") + f for f in frames)


def crc(pic, pal):
    return "%08x" % zlib.crc32(b"".join(bytes(pal[v]) for v in pic))


class BasicTests(unittest.TestCase):
    def test_key_frame(self):
        frame = bytes([0, 1, 0, 0]) + bytes(256 * 9) + bytes(106 * 66)
        out = parse(movie([frame]))
        self.assertEqual(out["frames"][0]["ok"], True)
        self.assertEqual(out["frames"][0]["key"], True)

    def test_bad_magic(self):
        with self.assertRaises(AvsError):
            parse(b"AVIMOVIE" + bytes(10))


class LayoutTests(unittest.TestCase):
    def test_palette_count_and_expansion(self):
        # first colour 5, three colours: 6-bit 0, 32, 63 must become 0, 130, 255.
        pal = bytes([0, 3, 0, 0]) + bytes([5, 0]) + bytes([3, 0])
        pal += bytes([0, 0, 0, 32, 32, 32, 63, 63, 63])
        frame = pal + bytes([0, 1, 0, 0]) + bytes(256 * 9) + bytes(106 * 66)
        d = Decoder()
        d.frame(frame)
        self.assertEqual(d.pal[5], (0, 0, 0))
        self.assertEqual(d.pal[6], (130, 130, 130))
        self.assertEqual(d.pal[7], (255, 255, 255))

    def test_palette_block_then_video_header(self):
        # After the palette data the *video* block header gives the sub-type.
        pal = bytes([0, 3, 0, 0]) + bytes([0, 0, 2, 0]) + bytes(6)
        vec = bytearray(256 * 4)
        vec[255 * 4:256 * 4] = bytes([2, 2, 2, 2])
        # sub-type 2 (2 x 2): change map with only block (0, 0) set, MSB-first.
        cols, rows = 159, 99
        row_bytes = (cols + 7) // 8
        cmap = bytearray(row_bytes * rows)
        cmap[0] = 0x80
        frame = pal + bytes([2, 1, 0, 0]) + vec + bytes(cmap) + bytes([255])
        d = Decoder()
        d.frame(frame)
        self.assertEqual((d.pic[0], d.pic[1], d.pic[318], d.pic[319]), (2, 2, 2, 2))
        self.assertEqual(d.pic[2], 0)

    def test_change_map_is_row_padded_and_msb_first(self):
        # 3 x 3 blocks: 106 columns -> 14 bytes per row.  Bit 0 of the *second*
        # block row's first byte selects block (0, 1), i.e. pixels y=3..5.
        cols, rows = 106, 66
        row_bytes = (cols + 7) // 8
        cmap = bytearray(row_bytes * rows)
        cmap[row_bytes] = 0x80
        vec = bytearray(256 * 9)
        vec[255 * 9:256 * 9] = bytes([7] * 9)
        frame = bytes([1, 1, 0, 0]) + bytes(vec) + bytes(cmap) + bytes([255])
        d = Decoder()
        d.frame(frame)
        self.assertEqual(d.pic[0], 0)
        self.assertEqual(d.pic[3 * 318], 7)
        self.assertEqual(d.pic[3 * 318 + 1], 7)

    def test_block_shape_of_sub_type_three(self):
        # Sub-type 3 is 2 wide by 3 high.
        cols, rows = 159, 66
        row_bytes = (cols + 7) // 8
        cmap = bytearray(row_bytes * rows)
        cmap[0] = 0x80
        vec = bytearray(256 * 6)
        vec[1 * 6:2 * 6] = bytes([1, 2, 3, 4, 5, 6])
        frame = bytes([3, 1, 0, 0]) + bytes(vec) + bytes(cmap) + bytes([1])
        d = Decoder()
        d.frame(frame)
        self.assertEqual([d.pic[y * 318 + x] for y in range(3) for x in range(2)],
                         [1, 2, 3, 4, 5, 6])


if __name__ == "__main__":
    unittest.main()
