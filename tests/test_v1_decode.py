import unittest
import zlib

from mspkit.msp import MspError, parse
from tests._helpers import count_white, make_v1, reference_pixels


class V1DecodeTests(unittest.TestCase):
    def test_solid_white_and_black_rows(self):
        out = parse(make_v1(8, 2, [0xFF, 0x00]))
        self.assertEqual(out["version"], 1)
        self.assertEqual(out["white"], 8)

    def test_msb_first_bit_order(self):
        # 0x80 = 1000_0000: with MSB-first ordering the white pixel is at
        # column 0, not column 7 (the old LSB-first bug reversed it).
        out = parse(make_v1(8, 1, [0x80]))
        self.assertEqual(out["white"], 1)

    def test_non_byte_aligned_width_masks_padding_bits(self):
        # Width 13: only the leading 5 bits of the second byte count.
        packed = [0xFF, 0xF8]  # second byte 1111_1000 -> bits 0..4 set
        out = parse(make_v1(13, 1, packed))
        # First byte contributes 8, second contributes 5 white pixels.
        self.assertEqual(out["white"], 13)

    def test_padding_bits_are_never_set(self):
        # 0x07 in the second byte sets only padding bits for a 13px row.
        out = parse(make_v1(13, 1, [0x00, 0x07]))
        self.assertEqual(out["white"], 0)

    def test_matches_independent_reference(self):
        packed = [0x81, 0x42, 0xC3, 0x24, 0xFF, 0x00, 0xAA, 0x55]
        out = parse(make_v1(16, 4, packed))
        expected = reference_pixels(16, 4, packed)
        self.assertEqual(out["white"], count_white(expected))
        self.assertEqual(out["picture_crc32"],
                         "%08x" % zlib.crc32(expected))

    def test_reversed_bit_order_would_differ(self):
        # Guard that the reference's LSB-first expansion really diverges,
        # proving the MSB-first assertion above is meaningful.
        packed = [0x80]
        msb = reference_pixels(8, 1, packed, lsb_first=False)
        lsb = reference_pixels(8, 1, packed, lsb_first=True)
        self.assertNotEqual(msb, lsb)
        self.assertEqual(msb[0], 255)
        self.assertEqual(lsb[7], 255)

    def test_truncated_raw_bitmap_rejected(self):
        # 16px wide needs 2 bytes/row, 2 rows => 4 bytes; supply only 3.
        with self.assertRaises(MspError):
            parse(make_v1(16, 2, [0xFF, 0xFF, 0x00]))

    def test_odd_width_stride_and_crc(self):
        packed = [0xAA, 0x0F]
        out = parse(make_v1(9, 1, packed))
        expected = reference_pixels(9, 1, packed)
        self.assertEqual(len(expected), 9)
        self.assertEqual(out["white"], count_white(expected))
        self.assertEqual(out["picture_crc32"],
                         "%08x" % zlib.crc32(expected))


if __name__ == "__main__":
    unittest.main()
