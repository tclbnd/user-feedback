import pathlib
import struct
import unittest

from cljrkit.cljr import CljrError, decode_frame, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def pack_group(y0, y1, y2, y3, cb, cr):
    """Pack one 4-pixel group the way cljrdec expects (MSB-first)."""
    word = ((y3 & 0x1F) << 27) | ((y2 & 0x1F) << 22) | ((y1 & 0x1F) << 17) \
        | ((y0 & 0x1F) << 12) | ((cb & 0x3F) << 6) | (cr & 0x3F)
    return struct.pack(">I", word)


def make_stream(width, height, frames):
    """Build a .cljr container from a list of raw frame byte strings."""
    hdr = b"CLJR" + struct.pack("<HHHH", width, height, len(frames), 0)
    body = b"".join(struct.pack("<I", len(f)) + f for f in frames)
    return hdr + body


class DecodeFrameTests(unittest.TestCase):
    def test_pixel_order_and_expansion(self):
        # One group: Y0..Y3 = 1,2,3,4; Cb = 5; Cr = 6.
        frame = pack_group(1, 2, 3, 4, 5, 6)
        y, u, v = decode_frame(frame, 4, 1)
        self.assertEqual(list(y), [1 << 3, 2 << 3, 3 << 3, 4 << 3])
        self.assertEqual(list(u), [5 << 2])
        self.assertEqual(list(v), [6 << 2])

    def test_full_scale_expansion(self):
        frame = pack_group(0, 31, 0, 31, 0, 63)
        y, u, v = decode_frame(frame, 4, 1)
        self.assertEqual(list(y), [0, 31 << 3, 0, 31 << 3])
        self.assertEqual(list(u), [0])
        self.assertEqual(list(v), [63 << 2])

    def test_odd_width_crops_partial_group(self):
        # width 6 -> two groups per row; last group only keeps 2 pixels.
        g0 = pack_group(10, 11, 12, 13, 20, 21)
        g1 = pack_group(14, 15, 30, 31, 22, 23)
        y, u, v = decode_frame(g0 + g1, 6, 1)
        self.assertEqual(len(y), 6)
        self.assertEqual(list(y), [v_ << 3 for v_ in (10, 11, 12, 13, 14, 15)])
        self.assertEqual(list(u), [20 << 2, 22 << 2])
        self.assertEqual(list(v), [21 << 2, 23 << 2])

    def test_multi_row(self):
        row = pack_group(1, 1, 1, 1, 2, 2)
        y, u, v = decode_frame(row * 3, 4, 3)
        self.assertEqual(len(y), 12)
        self.assertEqual(len(u), 3)
        self.assertEqual(len(v), 3)

    def test_truncated_frame(self):
        with self.assertRaises(CljrError):
            decode_frame(b"\x00" * 3, 4, 1)

    def test_invalid_dimensions(self):
        with self.assertRaises(CljrError):
            decode_frame(b"\x00" * 8, 0, 1)


class ParseTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "bars_8x4.cljr").read_bytes())
        for k in ("width", "height", "chroma_width", "frames", "crc32"):
            self.assertIn(k, r)

    def test_bars_known_values(self):
        r = parse((EX / "bars_8x4.cljr").read_bytes())
        self.assertEqual((r["width"], r["height"], r["chroma_width"]), (8, 4, 2))
        self.assertEqual(r["frames"], 1)
        self.assertEqual(r["first_y"], [32, 112, 192, 32, 120, 216, 72, 184])
        self.assertEqual(r["y_crc32"], "4901a963")
        self.assertEqual(r["u_crc32"], "e355c580")
        self.assertEqual(r["v_crc32"], "373eb645")
        self.assertEqual(r["crc32"], "ceb93df2")

    def test_odd_width_multiframe(self):
        r = parse((EX / "odd_width_clip.cljr").read_bytes())
        self.assertEqual((r["width"], r["height"], r["chroma_width"]), (6, 3, 2))
        self.assertEqual(r["frames"], 2)
        self.assertEqual(len(r["first_y"]), 8)
        self.assertEqual(r["y_crc32"], "fb34659c")
        self.assertEqual(r["u_crc32"], "7ee9d229")
        self.assertEqual(r["v_crc32"], "cd04fc1d")
        self.assertEqual(r["crc32"], "c0bb23da")

    def test_roundtrip_container(self):
        frame = pack_group(7, 8, 9, 10, 11, 12) * 2  # 4x2 frame
        r = parse(make_stream(4, 2, [frame, frame]))
        self.assertEqual(r["frames"], 2)
        self.assertEqual(r["first_y"], [56, 64, 72, 80, 56, 64, 72, 80])

    def test_bad_magic(self):
        with self.assertRaises(CljrError):
            parse(b"NOPE" + b"\x00" * 16)

    def test_short_header(self):
        with self.assertRaises(CljrError):
            parse(b"CLJR\x08\x00")

    def test_non_bytes_input(self):
        with self.assertRaises(CljrError):
            parse("CLJR....")

    def test_nonzero_reserved(self):
        data = b"CLJR" + struct.pack("<HHHH", 4, 1, 0, 1)
        with self.assertRaises(CljrError):
            parse(data)

    def test_zero_dimensions(self):
        data = b"CLJR" + struct.pack("<HHHH", 0, 4, 0, 0)
        with self.assertRaises(CljrError):
            parse(data)

    def test_truncated_frame_size(self):
        data = b"CLJR" + struct.pack("<HHHH", 4, 1, 1, 0) + b"\x04"
        with self.assertRaises(CljrError):
            parse(data)

    def test_truncated_frame_data(self):
        frame = pack_group(1, 2, 3, 4, 5, 6)
        data = make_stream(4, 1, [frame])[:-1]
        with self.assertRaises(CljrError):
            parse(data)

    def test_frame_size_too_small(self):
        frame = pack_group(1, 2, 3, 4, 5, 6)
        data = b"CLJR" + struct.pack("<HHHH", 4, 2, 1, 0) \
            + struct.pack("<I", len(frame)) + frame
        with self.assertRaises(CljrError):
            parse(data)

    def test_trailing_bytes(self):
        frame = pack_group(1, 2, 3, 4, 5, 6)
        data = make_stream(4, 1, [frame]) + b"\x00"
        with self.assertRaises(CljrError):
            parse(data)


if __name__ == "__main__":
    unittest.main()
