import struct
import unittest
import zlib

from mspkit.msp import MspError, parse
from tests._helpers import count_white, make_v1, make_v2, reference_pixels

W, H, STRIDE = 32, 4, 4


def expected_matrix(decoded_rows, stride, height):
    packed = bytearray(stride * height)
    for y, row in enumerate(decoded_rows):
        packed[y * stride:(y + 1) * stride] = row
    return packed


class V2HappyPathTests(unittest.TestCase):
    def test_all_rle_kinds_and_reference_crc(self):
        segments = [
            bytes([]),                              # empty -> all black row
            bytes([0xFD, 0xAA, 0x00]),              # repeat 4x AA, then EOL
            bytes([0x03, 0x12, 0x34, 0x56, 0x78]),  # literal 4, exact fit
            bytes([0x01, 0xF0, 0x56, 0xFF, 0x0F]),  # literal 2 + repeat 2
        ]
        decoded = [
            bytes([0, 0, 0, 0]),
            bytes([0xAA, 0xAA, 0xAA, 0xAA]),
            bytes([0x12, 0x34, 0x56, 0x78]),
            bytes([0xF0, 0x56, 0x0F, 0x0F]),
        ]
        out = parse(make_v2(W, H, segments))
        self.assertEqual(out["version"], 2)
        packed = expected_matrix(decoded, STRIDE, H)
        pixels = reference_pixels(W, H, packed)
        self.assertEqual(out["white"], count_white(pixels))
        self.assertEqual(out["picture_crc32"],
                         "%08x" % zlib.crc32(pixels))

    def test_literal_minimum_run_is_two_bytes(self):
        # control 0x01 -> copy the next two bytes verbatim.
        out = parse(make_v2(16, 1, [bytes([0x01, 0x12, 0x34])]))
        pixels = reference_pixels(16, 1, bytes([0x12, 0x34]))
        self.assertEqual(out["white"], count_white(pixels))

    def test_repeat_minimum_run_is_two_bytes(self):
        # control 0xFF -> 257 - 255 = 2 copies.
        out = parse(make_v2(16, 1, [bytes([0xFF, 0x7E])]))
        pixels = reference_pixels(16, 1, bytes([0x7E, 0x7E]))
        self.assertEqual(out["white"], count_white(pixels))

    def test_repeat_maximum_run(self):
        # control 0x80 -> 257 - 128 = 129 copies. Use a 129-byte stride
        # (width 1025..1032) so the longest legal run fits exactly once.
        width, height = 1032, 2
        stride = 129
        segments = [bytes([0x80, 0x00]), bytes([])]
        out = parse(make_v2(width, height, segments))
        # Row 0 is 129 zero bytes; row 1 empty -> all black pixels.
        self.assertEqual(out["white"], 0)
        self.assertEqual(out["width"] * out["height"], width * height)
        self.assertEqual(stride, 129)

    def test_empty_segment_is_blank_row(self):
        out = parse(make_v2(8, 2, [bytes([]), bytes([])]))
        self.assertEqual(out["white"], 0)

    def test_short_scanline_is_zero_padded(self):
        # One literal of two bytes in a 4-byte stride: rest padded black.
        out = parse(make_v2(32, 1, [bytes([0x01, 0xFF, 0xFF])]))
        pixels = reference_pixels(32, 1, bytes([0xFF, 0xFF, 0x00, 0x00]))
        self.assertEqual(out["white"], count_white(pixels))
        self.assertEqual(out["white"], 16)

    def test_eol_terminates_before_padding(self):
        # Repeated value then an explicit EOL; the row is padded to stride.
        out = parse(make_v2(16, 1, [bytes([0xFF, 0xFF, 0x00])]))
        pixels = reference_pixels(16, 1, bytes([0xFF, 0xFF]))
        self.assertEqual(out["white"], count_white(pixels))

    def test_v2_and_v1_bit_order_agree(self):
        # Same packed bytes reached via RLE vs raw must yield identical CRC.
        packed = bytes([0x80, 0x01])
        v1 = parse(make_v1(16, 1, packed))
        v2 = parse(make_v2(16, 1, [bytes([0x01, 0x80, 0x01])]))
        self.assertEqual(v2["white"], v1["white"])
        self.assertEqual(v2["picture_crc32"], v1["picture_crc32"])


class V2ErrorTests(unittest.TestCase):
    def test_truncated_length_table(self):
        blob = bytearray(make_v2(8, 4, [b""] * 4))
        # Chop the file so fewer than height*2 table bytes remain.
        with self.assertRaises(MspError):
            parse(bytes(blob[:32 + 4]))

    def test_truncated_compressed_stream(self):
        # Table claims a 5-byte segment but the stream is missing bytes.
        blob = bytearray(make_v2(8, 1, [bytes([0x03, 0x11, 0x22, 0x33])]))
        with self.assertRaises(MspError):
            parse(bytes(blob[:-1]))

    def test_literal_overruns_segment(self):
        # control 0x03 wants 4 literal bytes, only 2 provided.
        with self.assertRaises(MspError):
            parse(make_v2(32, 1, [bytes([0x03, 0x11, 0x22])]))

    def test_repeat_without_value_byte(self):
        with self.assertRaises(MspError):
            parse(make_v2(32, 1, [bytes([0xFE])]))

    def test_literal_overflow_across_scanline(self):
        # Literal claims 4 bytes but the stride for 16px is only 2.
        with self.assertRaises(MspError):
            parse(make_v2(16, 1, [bytes([0x03, 0x11, 0x22, 0x33, 0x44])]))

    def test_repeat_overflow_across_scanline(self):
        # 0xFD -> 4 repeats into a 2-byte stride.
        with self.assertRaises(MspError):
            parse(make_v2(16, 1, [bytes([0xFD, 0xAA])]))

    def test_stray_bytes_after_eol(self):
        # 0x00 ends the line; a byte following it inside the segment is invalid.
        with self.assertRaises(MspError):
            parse(make_v2(32, 1, [bytes([0x00, 0x11])]))

    def test_oversized_table_length_drains_stream(self):
        # A corrupt length pointing beyond the file must be caught.
        blob = bytearray(make_v2(8, 1, [bytes([0x01, 0xAA, 0xBB])]))
        # Patch the single row-length word (offset 32) to a huge value.
        struct.pack_into("<H", blob, 32, 0xFFFF)
        with self.assertRaises(MspError):
            parse(bytes(blob))

    def test_segments_do_not_leak_between_rows(self):
        # Two rows: a literal that exactly fills row 0 must not consume the
        # bytes belonging to row 1.
        segments = [
            bytes([0x01, 0xAA, 0xBB]),  # row 0: 2 bytes, stride 2
            bytes([0x01, 0xCC, 0xDD]),  # row 1: 2 bytes, stride 2
        ]
        out = parse(make_v2(16, 2, segments))
        packed = bytes([0xAA, 0xBB, 0xCC, 0xDD])
        pixels = reference_pixels(16, 2, packed)
        self.assertEqual(out["white"], count_white(pixels))


if __name__ == "__main__":
    unittest.main()
