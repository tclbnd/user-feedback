import pathlib
import struct
import unittest

from wpgkit.tables import DEFAULT_WPG_PALETTE
from wpgkit.wpg import (
    MAGIC,
    WpgError,
    parse,
    _decode_rle,
    _read_record_size,
    _unpack_pixels,
)

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


# ---------------------------------------------------------------------------
# Synthetic WPG1 builders
# ---------------------------------------------------------------------------

def wpg_header(enc_flag=0, offset=16):
    return (MAGIC + struct.pack("<I", offset) + bytes([1, 0x16, 1, enc_flag])
            + b"\x00\x00\x00\x00")


def record(rtype, body, size_form=1):
    """Wrap a record body using the 1-, 3- or 5-byte size encoding."""
    size = len(body)
    if size_form == 1:
        prefix = bytes([rtype, size])
    elif size_form == 3:
        prefix = bytes([rtype, 0xFF]) + struct.pack("<H", size)
    elif size_form == 5:
        prefix = bytes([rtype, 0xFF, 0x00, 0x00]) + struct.pack("<I", size)
    else:
        raise ValueError(size_form)
    return prefix + body


def end_record():
    return bytes([0x10, 0x00])


def bitmap1(w, h, bpp, rle, dpi=72):
    return struct.pack("<5H", w, h, bpp, dpi, dpi) + rle


def bitmap2(w, h, bpp, rle, dpi=96):
    # Six reserved bytes, then width/height/extent-x/extent-y/bpp/dpi/dpi.
    return (b"\x00" * 6 + struct.pack("<7H", w, h, w, h, bpp, dpi, dpi)
            + rle)


def color_map(start, rgb_triplets):
    flat = b"".join(bytes(t) for t in rgb_triplets)
    return struct.pack("<HH", start, len(rgb_triplets)) + flat


def build(records, enc_flag=0, offset=16):
    return wpg_header(enc_flag, offset) + b"".join(records) + end_record()


# ---------------------------------------------------------------------------
# Golden example files
# ---------------------------------------------------------------------------

class WpgExampleTests(unittest.TestCase):
    def test_bmp1_4bit(self):
        r = parse((EX / "bmp1_4bit.wpg").read_bytes())
        self.assertEqual(r["width"], 16)
        self.assertEqual(r["height"], 8)
        self.assertEqual(r["bpp"], 4)
        self.assertEqual(r["record_type"], 0x0B)
        self.assertEqual(r["records"], 3)
        self.assertEqual(r["pixels"], 128)
        self.assertEqual(len(r["first_row"]), 8)
        self.assertEqual(r["first_row"][:2], [[0, 0, 0], [0, 0, 0]])
        # Row 0 nibbles: 0 0 1 2 3 4 5 6 -> default palette indices.
        self.assertEqual(r["first_row"][4], list(DEFAULT_WPG_PALETTE[1]))
        self.assertEqual(r["first_row"][7], list(DEFAULT_WPG_PALETTE[4]))
        self.assertEqual(r["picture_crc32"], "d21889a9")

    def test_bmp2_8bit_local_palette(self):
        r = parse((EX / "bmp2_8bit_pal.wpg").read_bytes())
        self.assertEqual((r["width"], r["height"], r["bpp"]), (24, 12, 8))
        self.assertEqual(r["record_type"], 0x14)
        self.assertEqual(r["records"], 4)
        self.assertEqual(r["pixels"], 288)
        # Row 0 starts at color-map index 10, locally overridden to
        # (10, 250, 0); the default palette must not leak through.
        self.assertEqual(r["first_row"][0], [10, 250, 0])
        self.assertNotEqual(DEFAULT_WPG_PALETTE[10], (10, 250, 0))
        self.assertEqual(r["picture_crc32"], "6e7d27db")

    def test_bad_magic(self):
        with self.assertRaises(WpgError):
            parse(b"NOT_WPG_HEADER_0")


# ---------------------------------------------------------------------------
# File header validation
# ---------------------------------------------------------------------------

class WpgHeaderTests(unittest.TestCase):
    def test_truncated_header(self):
        for blob in (b"", b"\xffWPC", b"\x00" * 15):
            with self.assertRaises(WpgError):
                parse(blob)

    def test_encryption_flag_intercepts(self):
        bmp = record(0x0B, bitmap1(2, 2, 8, b"\x04\x01\x02\x03\x04"))
        with self.assertRaises(WpgError) as ctx:
            parse(build([bmp], enc_flag=0x55))
        self.assertIn("encrypt", str(ctx.exception))

    def test_bad_record_offset(self):
        bmp = record(0x0B, bitmap1(1, 1, 8, b"\x01\x07"))
        for off in (0, 8, 15, 9999):
            with self.assertRaises(WpgError):
                parse(build([bmp], offset=off))

    def test_no_bitmap_record(self):
        junk = record(0x01, b"\xaa\xbb")
        with self.assertRaises(WpgError):
            parse(build([junk]))


# ---------------------------------------------------------------------------
# Variable-length record sizes and record skipping
# ---------------------------------------------------------------------------

class WpgRecordTests(unittest.TestCase):
    def test_size_forms_are_equivalent(self):
        body = bitmap1(4, 2, 8, b"\x08" + bytes(range(8)))
        golden = parse(build([record(0x0B, body, 1)]))
        for form in (3, 5):
            r = parse(build([record(0x0B, body, form)]))
            self.assertEqual(r["width"], golden["width"])
            self.assertEqual(r["picture_crc32"], golden["picture_crc32"])

    def test_size_reader_directly(self):
        self.assertEqual(_read_record_size(b"\x09rest", 0), (9, 1))
        self.assertEqual(
            _read_record_size(b"\xff\x39\x01rest", 0), (0x0139, 3))
        self.assertEqual(
            _read_record_size(b"\xff\x00\x00\x78\x56\x34\x12rest", 0),
            (0x12345678, 7))

    def test_truncated_size_encoding(self):
        with self.assertRaises(WpgError):
            _read_record_size(b"\xff", 0)
        with self.assertRaises(WpgError):
            _read_record_size(b"\xff\x01", 0)
        with self.assertRaises(WpgError):
            _read_record_size(b"\xff\x00\x00\x01", 0)

    def test_non_bitmap_records_are_skipped_but_counted(self):
        unknown = record(0x01, b"\xde\xad\xbe\xef")
        window = record(0x0F, struct.pack("<3H", 1, 4, 2))
        bmp = record(0x0B, bitmap1(4, 2, 8, b"\x08" + bytes(range(8))))
        r = parse(build([unknown, window, bmp]))
        self.assertEqual(r["records"], 4)  # unknown + window + bitmap + end
        self.assertEqual(r["width"], 4)

    def test_record_body_past_eof(self):
        # Type 0x01 declares 4 bytes but only 2 are present before End.
        blob = wpg_header() + bytes([0x01, 0x04, 0xAA, 0xBB])
        with self.assertRaises(WpgError):
            parse(blob)


# ---------------------------------------------------------------------------
# Color Map (0x0E) local palette override
# ---------------------------------------------------------------------------

class WpgColorMapTests(unittest.TestCase):
    def test_local_override_and_default_fallback(self):
        cmap = record(0x0E, color_map(0, [(1, 2, 3), (4, 5, 6)]))
        # 4 pixels: indices 0, 1, 2, 3. 0/1 overridden; 2/3 stay default.
        bmp = record(0x0B, bitmap1(4, 1, 8, b"\x04\x00\x01\x02\x03"))
        r = parse(build([cmap, bmp]))
        self.assertEqual(r["first_row"][0], [1, 2, 3])
        self.assertEqual(r["first_row"][1], [4, 5, 6])
        self.assertEqual(r["first_row"][2], list(DEFAULT_WPG_PALETTE[2]))
        self.assertEqual(r["first_row"][3], list(DEFAULT_WPG_PALETTE[3]))

    def test_color_map_does_not_leak_between_files(self):
        cmap = record(0x0E, color_map(0, [(9, 9, 9)]))
        bmp = record(0x0B, bitmap1(1, 1, 8, b"\x01\x00"))
        overridden = parse(build([cmap, bmp]))
        fresh = parse(build([bmp]))
        self.assertEqual(overridden["first_row"][0], [9, 9, 9])
        self.assertEqual(fresh["first_row"][0], list(DEFAULT_WPG_PALETTE[0]))

    def test_bad_color_map(self):
        cmap = record(0x0E, struct.pack("<HH", 255, 2) + b"\x00" * 6)
        bmp = record(0x0B, bitmap1(1, 1, 8, b"\x01\x00"))
        with self.assertRaises(WpgError):
            parse(build([cmap, bmp]))
        with self.assertRaises(WpgError):
            parse(build([record(0x0E, b"\x01\x00")]))


# ---------------------------------------------------------------------------
# Bitmap Type 1 / Type 2 headers and bit-depth unpacking
# ---------------------------------------------------------------------------

class WpgBitmapTests(unittest.TestCase):
    def test_type1_8bit_literal(self):
        r = parse(build([record(0x0B, bitmap1(2, 2, 8,
                                              b"\x04\xa0\xb0\xc0\xd0"))]))
        self.assertEqual(r["record_type"], 0x0B)
        self.assertEqual(r["pixels"], 4)
        self.assertEqual(r["first_row"][0], list(DEFAULT_WPG_PALETTE[0xA0]))
        self.assertEqual(r["first_row"][1], list(DEFAULT_WPG_PALETTE[0xB0]))

    def test_type2_header_layout(self):
        body = bitmap2(4, 2, 8, b"\x08" + bytes(range(8)))
        r = parse(build([record(0x14, body)]))
        self.assertEqual(r["record_type"], 0x14)
        self.assertEqual((r["width"], r["height"], r["bpp"]), (4, 2, 8))
        self.assertEqual(r["first_row"],
                         [list(DEFAULT_WPG_PALETTE[i]) for i in range(4)])

    def test_1bit_unpacking_msb_first(self):
        # 0xA5 -> 1 0 1 0 0 1 0 1
        r = parse(build([record(0x0B, bitmap1(8, 1, 1, b"\x01\xa5"))]))
        self.assertEqual(r["first_row"][0], list(DEFAULT_WPG_PALETTE[1]))
        self.assertEqual(r["first_row"][1], list(DEFAULT_WPG_PALETTE[0]))
        self.assertEqual(r["first_row"][2], list(DEFAULT_WPG_PALETTE[1]))
        self.assertEqual(r["first_row"][7], list(DEFAULT_WPG_PALETTE[1]))

    def test_2bit_unpacking(self):
        # 0xE4 -> 11 10 01 00 -> 3 2 1 0
        indices = _unpack_pixels(b"\xe4", 4, 1, 2)
        self.assertEqual(indices, [3, 2, 1, 0])

    def test_4bit_unpacking_and_padding(self):
        # 0x39 -> 3, 9; width 3 means the low nibble is padding, skipped.
        self.assertEqual(_unpack_pixels(b"\x39", 2, 1, 4), [3, 9])
        r = parse(build([record(0x0B,
                                bitmap1(3, 1, 4, b"\x02\x39\x00"))]))
        self.assertEqual(r["first_row"],
                         [list(DEFAULT_WPG_PALETTE[i]) for i in (3, 9, 0)])

    def test_unsupported_bpp(self):
        with self.assertRaises(WpgError):
            parse(build([record(0x0B, bitmap1(2, 2, 16, b"\x00\x00"))]))


# ---------------------------------------------------------------------------
# WPG four-branch RLE
# ---------------------------------------------------------------------------

class WpgRleTests(unittest.TestCase):
    def test_literal_branch(self):
        self.assertEqual(_decode_rle(b"\x04\x11\x22\x33\x44", 2, 4),
                         (b"\x11\x22\x33\x44", 5))

    def test_byte_repeat_branch(self):
        # 0x82 -> repeat next byte (0x82 & 0x7F) = 2 times.
        self.assertEqual(_decode_rle(b"\x82\x7a\x82\x7a", 2, 4),
                         (b"\x7a" * 4, 4))

    def test_zero_run_branch(self):
        self.assertEqual(_decode_rle(b"\x00\x04", 2, 4), (b"\x00" * 4, 2))

    def test_scanline_repeat_branch(self):
        # Row 0 literal, then two copies of the previous scanline.
        out, used = _decode_rle(b"\x02\x11\x22\x80\x02", 2, 6)
        self.assertEqual(out, b"\x11\x22\x11\x22\x11\x22")
        self.assertEqual(used, 5)

    def test_scanline_repeat_before_first_row_is_zeros(self):
        out, _ = _decode_rle(b"\x80\x01\x02\x33\x44", 2, 4)
        self.assertEqual(out, b"\x00\x00\x33\x44")

    def test_mid_row_scanline_block_copy(self):
        # Start with a full scanline, then repeat at a mid-row position:
        # each repeat appends the last row_size bytes of the output.
        out, _ = _decode_rle(
            b"\x04\x11\x22\x33\x44\x02\xab\xcd\x80\x01", 4, 10)
        self.assertEqual(out,
                         b"\x11\x22\x33\x44\xab\xcd" + b"\x33\x44\xab\xcd")

    def test_rle_truncation_and_overrun(self):
        with self.assertRaises(WpgError):
            _decode_rle(b"\x04\x01\x02", 2, 4)        # literal short
        with self.assertRaises(WpgError):
            _decode_rle(b"\x82\x7a", 2, 4)            # stream ends early
        with self.assertRaises(WpgError):
            _decode_rle(b"\x05\x01\x02\x03\x04\x05", 2, 4)  # overrun
        with self.assertRaises(WpgError):
            _decode_rle(b"\x00", 2, 4)
        with self.assertRaises(WpgError):
            _decode_rle(b"\x80", 2, 4)


if __name__ == "__main__":
    unittest.main()
