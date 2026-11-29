import unittest

from seqkit.tiertex import Decoder, SeqError, W, parse


def tsq(frames):
    return b"TSEQVID\0" + len(frames).to_bytes(4, "little") + b"".join(len(f).to_bytes(4, "little") + f for f in frames)


class BasicTests(unittest.TestCase):
    def test_single_pixel(self):
        ops = bytes([0xC0]) + bytes(127)
        out = parse(tsq([bytes([2]) + ops + bytes([0x80, 7])]))
        self.assertTrue(out["frames"][0]["ok"])
        self.assertEqual(out["colours"], 2)

    def test_not_seq(self):
        with self.assertRaises(SeqError):
            parse(b"TSEQVIX\0" + bytes(4))


class FrameLayoutTests(unittest.TestCase):
    """One frame exercising the palette, a pixel list, a colour-table
    block and a transposed RLE block, as the Tiertex engine writes them."""

    def test_frame_layout(self):
        pal = bytearray(768)
        pal[3:6] = bytes([63, 0, 0])   # index 1
        pal[6:9] = bytes([32, 16, 0])  # index 2
        opmap = bytes([0xD4]) + bytes(127)  # block ops: 3, 1, 1, then 0
        # block 0 (op 3, pixel list): set x=5, y=2 to 7, then stop
        blk0 = bytes([(2 << 3) | 5 | 0x80, 7])
        # block 1 (op 1, colour table): 2 colours, every pixel = colour 10
        blk1 = bytes([2, 9, 10]) + bytes([0x55] * 16)
        # block 2 (op 1, RLE transposed): literals 0..63
        blk2 = bytes([0x82]) + bytes([0x77, 0x77, 0x77, 0x77, 0x71]) + bytes(range(64))
        body = bytes([3]) + bytes(pal) + opmap + blk0 + blk1 + blk2
        dec = Decoder()
        dec.frame(body)
        # 6-bit palette components expand as (v << 2) | (v >> 4)
        self.assertEqual(dec.pal[1], 0xFF0000)
        self.assertEqual(dec.pal[2], 0x824100)
        # pixel list: x = pos & 7, y = pos >> 3
        self.assertEqual(dec.pic[2 * W + 5], 7)
        # colour-table block fills from the table
        self.assertEqual(dec.pic[8], 10)
        # transposed RLE block: pixel (x, y) = unpacked[y + x * 8]
        self.assertEqual(dec.pic[17], 8)
        self.assertEqual(dec.pic[W + 16], 1)


if __name__ == "__main__":
    unittest.main()
