import os
import struct
import unittest
import zlib

from bpskit.bps import BpsError, parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pack(w, h, bpp, payload):
    return b"8BPSIMG0" + struct.pack("<HHB", w, h, bpp) + payload


def frame(w, h, bpp, plane_streams):
    """Build a complete 8BPS payload from one PackBits stream per source plane.

    ``plane_streams`` is a list (one entry per source plane) of lists (one
    encoded row per scan line).
    """
    planes = len(plane_streams)
    table = bytearray()
    body = bytearray()
    for rows in plane_streams:
        for row in rows:
            table += struct.pack(">H", len(row))
            body += row
    return pack(w, h, bpp, bytes(table) + bytes(body))


def long_run(count, value):
    """Extended long repeat escape: 0x80 + u16be count + fill byte."""
    return bytes([0x80]) + struct.pack(">H", count) + bytes([value])


def crc(data):
    return "%08x" % zlib.crc32(data)


class BasicTests(unittest.TestCase):
    def test_8bpp_single_row(self):
        # 4x1 8bpp: line len=5, literal count=4 (code=3) + 4 bytes
        payload = struct.pack(">H", 5) + bytes([3, 10, 20, 30, 40])
        out = parse(pack(4, 1, 8, payload))
        self.assertEqual(out["picture_crc32"], crc(bytes([10, 20, 30, 40])))

    def test_bad_magic(self):
        with self.assertRaises(BpsError):
            parse(b"NOT8BPS!" + bytes(16))


class DepthAndPlanesTests(unittest.TestCase):
    def test_8bpp_metadata_and_single_plane(self):
        w, h = 3, 2
        rows = [
            bytes([2, 1, 2, 3]),          # literal 1,2,3
            bytes([0xFE, 9]),             # repeat 3x9
        ]
        out = parse(frame(w, h, 8, [rows]))
        self.assertEqual((out["width"], out["height"], out["bpp"], out["planes"]),
                         (w, h, 8, 1))
        pixels = bytes([1, 2, 3, 9, 9, 9])
        self.assertEqual(out["plane_crcs"], [crc(pixels)])
        self.assertEqual(out["picture_crc32"], crc(pixels))

    def test_24bpp_source_BRG_remapped_to_GBR(self):
        w, h = 2, 1
        b = bytes([10, 11])
        r = bytes([20, 21])
        g = bytes([30, 31])
        lit = lambda px: bytes([len(px) - 1]) + px
        out = parse(frame(w, h, 24, [[lit(b)], [lit(r)], [lit(g)]]))
        self.assertEqual(out["planes"], 3)
        # Output layout must be [G, B, R], not the on-disk B, R, G order.
        self.assertEqual(out["plane_crcs"], [crc(g), crc(b), crc(r)])
        self.assertEqual(out["picture_crc32"], crc(g + b + r))

    def test_32bpp_source_BRGA_remapped_to_GBRA(self):
        w, h = 2, 1
        b = bytes([1, 2])
        r = bytes([3, 4])
        g = bytes([5, 6])
        a = bytes([7, 8])
        lit = lambda px: bytes([len(px) - 1]) + px
        out = parse(frame(w, h, 32, [[lit(b)], [lit(r)], [lit(g)], [lit(a)]]))
        self.assertEqual(out["planes"], 4)
        self.assertEqual(out["plane_crcs"],
                         [crc(g), crc(b), crc(r), crc(a)])
        self.assertEqual(out["picture_crc32"], crc(g + b + r + a))

    def test_unsupported_depth_rejected(self):
        payload = struct.pack(">H", 1) + bytes([0x80])
        with self.assertRaises(BpsError):
            parse(pack(1, 1, 16, payload))

    def test_zero_dimensions_rejected(self):
        with self.assertRaises(BpsError):
            parse(pack(0, 4, 8, bytes(8)))
        with self.assertRaises(BpsError):
            parse(pack(4, 0, 8, bytes(8)))


class PackBitsStateMachineTests(unittest.TestCase):
    def test_wide_extended_long_run_example(self):
        # Width 130 cannot be covered by a plain repeat (max 128); the 0x80
        # extended escape carries the big-endian u16 run count plus fill byte.
        # The escape fills the first 128 samples (only valid while more than
        # 128 samples remain), then a classic repeat code fills the last two.
        stream = long_run(128, 0x55) + bytes([0xFE, 0x55])
        payload = struct.pack(">H", len(stream)) + stream
        out = parse(pack(130, 1, 8, payload))
        self.assertEqual(out["plane_crcs"], [crc(bytes([0x55]) * 130)])

    def test_extended_run_exactly_fills_wide_line(self):
        w = 300
        payload = struct.pack(">H", 4) + long_run(w, 0xAB)
        out = parse(pack(w, 1, 8, payload))
        self.assertEqual(out["picture_crc32"], crc(bytes([0xAB]) * w))

    def test_classic_repeat_max_128(self):
        w, h = 128, 1
        # code 0x81 -> 128 copies
        payload = struct.pack(">H", 2) + bytes([0x81, 0x77])
        out = parse(pack(w, h, 8, payload))
        self.assertEqual(out["picture_crc32"], crc(bytes([0x77]) * 128))

    def test_mixed_literal_repeat_and_noop(self):
        # no-op (0x80), literal [1,2], repeat 3x4, literal [5]
        row = bytes([0x80, 1, 1, 2, 0xFE, 4, 0, 5])
        out = parse(frame(6, 1, 8, [[row]]))
        self.assertEqual(out["picture_crc32"],
                         crc(bytes([1, 2, 4, 4, 4, 5])))

    def test_bare_0x80_at_segment_end_is_noop(self):
        # Trailing bare 0x80 with no escape operands: must not raise.
        row = bytes([0, 42, 0x80])
        out = parse(frame(1, 1, 8, [[row]]))
        self.assertEqual(out["picture_crc32"], crc(bytes([42])))

    def test_literal_overflow_is_clamped_to_row_width(self):
        # Literal claims 4 bytes but the line only needs 2; the extra bytes
        # stay inside the declared segment and must be tolerated.
        row = bytes([3, 1, 2, 3, 4])
        out = parse(frame(2, 1, 8, [[row]]))
        self.assertEqual(out["picture_crc32"], crc(bytes([1, 2])))

    def test_repeat_overflow_is_clamped_to_row_width(self):
        # Repeat asks for 5 samples on a 2-wide line: clamp, do not overflow.
        row = bytes([0xFC, 9])
        out = parse(frame(2, 1, 8, [[row]]))
        self.assertEqual(out["picture_crc32"], crc(bytes([9, 9])))

    def test_0x80_is_noop_on_narrow_lines(self):
        # On lines that a normal repeat could finish, 0x80 is always the
        # classic no-op even when three bytes happen to follow it.  The bytes
        # after it are parsed as ordinary control codes (literal count=1).
        row = bytes([0x80, 0x00, 0x02, 0x00, 0x33])
        out = parse(frame(2, 1, 8, [[row]]))
        self.assertEqual(out["picture_crc32"], crc(bytes([0x02, 0x33])))

    def test_extended_run_overflow_is_clamped(self):
        # A 200-wide line: the extended run asks for 256 samples but only
        # 200 remain, so it must fill the line without overrunning it.
        w = 200
        row = long_run(256, 0x33)
        out = parse(frame(w, 1, 8, [[row]]))
        self.assertEqual(out["picture_crc32"], crc(bytes([0x33]) * w))

    def test_extended_run_then_literal_on_wide_line(self):
        # 130-wide line: extended run fills 128, classic literal fills 2.
        row = long_run(128, 0x11) + bytes([1, 0x22, 0x33])
        out = parse(frame(130, 1, 8, [[row]]))
        expected = bytes([0x11]) * 128 + bytes([0x22, 0x33])
        self.assertEqual(out["picture_crc32"], crc(expected))

    def test_overflow_does_not_corrupt_following_row(self):
        row0 = bytes([0xFC, 7])            # 5x7, line width 2 -> clamped
        row1 = bytes([1, 8, 9])            # literal 8,9
        out = parse(frame(2, 2, 8, [[row0, row1]]))
        self.assertEqual(out["picture_crc32"],
                         crc(bytes([7, 7, 8, 9])))


class TruncationTests(unittest.TestCase):
    def test_header_below_minimum_size(self):
        with self.assertRaises(BpsError):
            parse(b"8BPSIMG0" + bytes(4))

    def test_payload_smaller_than_line_table(self):
        # 24bpp 2x2 needs 12 table bytes; a shorter payload cannot hold them.
        data = pack(2, 2, 24, bytes(11))
        with self.assertRaises(BpsError):
            parse(data)

    def test_payload_exactly_table_size_is_legal_blank_rows(self):
        # Zero-length rows are legal: payload consisting of the table alone
        # decodes to a fully zeroed image.
        out = parse(pack(2, 1, 8, struct.pack(">H", 0)))
        self.assertEqual(out["picture_crc32"], crc(bytes(2)))

    def test_row_segment_runs_past_end_of_stream(self):
        # Table claims a 10-byte row but only 2 bytes follow.
        payload = struct.pack(">H", 10) + bytes([0, 1])
        with self.assertRaises(BpsError):
            parse(pack(2, 1, 8, payload))

    def test_literal_run_truncated_mid_segment(self):
        # code 3 means 4 literal bytes, only 2 available.
        payload = struct.pack(">H", 4) + bytes([3, 1, 2])
        with self.assertRaises(BpsError):
            parse(pack(4, 1, 8, payload))

    def test_repeat_value_missing(self):
        payload = struct.pack(">H", 1) + bytes([0xFE])
        with self.assertRaises(BpsError):
            parse(pack(3, 1, 8, payload))

    def test_row_ends_before_width_filled(self):
        # One literal byte only, but the line needs four samples.
        payload = struct.pack(">H", 2) + bytes([0, 1])
        with self.assertRaises(BpsError):
            parse(pack(4, 1, 8, payload))

    def test_extended_run_operands_truncated(self):
        # Escape prefix without the full u16+value triple -> no-op then the
        # segment ends before the width is filled.
        payload = struct.pack(">H", 2) + bytes([0x80, 0x00])
        with self.assertRaises(BpsError):
            parse(pack(2, 1, 8, payload))

    def test_extended_run_operands_truncated_on_wide_line(self):
        # Width 130 forces escape interpretation, but only two bytes follow.
        payload = struct.pack(">H", 3) + bytes([0x80, 0x00, 0x7A])
        with self.assertRaises(BpsError):
            parse(pack(130, 1, 8, payload))


class ExampleFileTests(unittest.TestCase):
    def test_bars_24_example(self):
        with open(os.path.join(ROOT, "examples", "bars_24.8bps"), "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["width"], out["height"], out["bpp"]), (4, 2, 24))
        self.assertEqual(out["planes"], 3)
        # [G, B, R] layout for the two rows.
        g = bytes([10, 20, 30, 40, 50, 55, 60, 65])
        b = bytes([200, 210, 220, 230, 240, 245, 250, 255])
        r = bytes([100, 110, 120, 130, 140, 145, 150, 155])
        self.assertEqual(out["plane_crcs"], [crc(g), crc(b), crc(r)])
        self.assertEqual(out["picture_crc32"], crc(g + b + r))

    def test_wide_repeat_example(self):
        with open(os.path.join(ROOT, "examples", "wide_repeat.8bps"), "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["width"], out["height"], out["bpp"]),
                         (130, 1, 8))
        self.assertEqual(out["plane_crcs"], [crc(bytes([0x55]) * 130)])


if __name__ == "__main__":
    unittest.main()
