import struct
import unittest
import zlib

from xbinkit.font import CGA_FONT_8, CGA_PALETTE, VGA_FONT_16
from xbinkit.xbin import XbinError, parse

HEADER = b"XBIN\x1a"


def make_xbin(cols, rows, font_height, flags, palette=None, font=None, payload=b""):
    """Assemble an XBIN file from its component sections."""
    data = HEADER + struct.pack("<HHBB", cols, rows, font_height, flags)
    if flags & 0x01:
        data += bytes(palette)
    if flags & 0x02:
        data += bytes(font)
    return data + bytes(payload)


def palette_bytes(entries):
    """Encode 16 (r, g, b) tuples as 6-bit VGA palette bytes."""
    return [value for entry in entries for value in entry]


def expand(entries):
    """Expand 6-bit components to the 8-bit values the renderer should use."""
    return tuple((r * 4, g * 4, b * 4) for r, g, b in entries)


def expected_crc(cols, rows, font_height, cells, font, palette):
    """Independently render the expected RGB24 bitmap and CRC it."""
    width = cols * 8
    bitmap = bytearray(width * rows * font_height * 3)
    for row in range(rows):
        for col in range(cols):
            index = (row * cols + col) * 2
            char, attr = cells[index], cells[index + 1]
            fg = palette[attr & 0x0F]
            bg = palette[(attr >> 4) & 0x0F]
            for gy in range(font_height):
                bits = font[char * font_height + gy]
                for gx in range(8):
                    color = fg if bits & (0x80 >> gx) else bg
                    offset = ((row * font_height + gy) * width + col * 8 + gx) * 3
                    bitmap[offset:offset + 3] = bytes(color)
    return "%08x" % zlib.crc32(bitmap)


class HeaderTests(unittest.TestCase):
    def test_raw_2x1_cell(self):
        data = b"XBIN" + struct.pack("<HHBB", 2, 1, 8, 0) + bytes([0x41, 0x1F, 0x42, 0x2E])
        out = parse(data)
        self.assertEqual((out["width"], out["height"]), (16, 8))
        self.assertFalse(out["compressed"])
        self.assertEqual(out["font_height"], 8)

    def test_bad_magic(self):
        with self.assertRaises(XbinError):
            parse(b"NOTXB" + bytes(16))

    def test_short_header(self):
        with self.assertRaises(XbinError):
            parse(HEADER)

    def test_zero_geometry_rejected(self):
        with self.assertRaises(XbinError):
            parse(make_xbin(0, 1, 8, 0, payload=bytes(2)))
        with self.assertRaises(XbinError):
            parse(make_xbin(1, 0, 8, 0, payload=bytes(2)))

    def test_font_height_bounds(self):
        with self.assertRaises(XbinError):
            parse(make_xbin(1, 1, 0, 0, payload=bytes(2)))
        with self.assertRaises(XbinError):
            parse(make_xbin(1, 1, 33, 0, payload=bytes(2)))


class PayloadValidationTests(unittest.TestCase):
    def test_raw_needs_at_least_one_cell(self):
        with self.assertRaises(XbinError):
            parse(make_xbin(1, 1, 8, 0, payload=b""))

    def test_compressed_needs_data(self):
        with self.assertRaises(XbinError):
            parse(make_xbin(1, 1, 8, 0x04, payload=b""))

    def test_truncated_palette(self):
        data = HEADER + struct.pack("<HHBB", 1, 1, 8, 0x01) + bytes(10)
        with self.assertRaises(XbinError):
            parse(data)

    def test_truncated_font(self):
        data = HEADER + struct.pack("<HHBB", 1, 1, 8, 0x02) + bytes(20)
        with self.assertRaises(XbinError):
            parse(data)

    def test_short_raw_data_is_zero_filled(self):
        # Only the first of two cells is present; the rest must stay blank.
        data = make_xbin(2, 1, 8, 0, payload=[0x41, 0x0F])
        out = parse(data)
        cells = bytes([0x41, 0x0F, 0x00, 0x00])
        self.assertEqual(out["picture_crc32"],
                         expected_crc(2, 1, 8, cells, CGA_FONT_8, CGA_PALETTE))


class BuiltinFontTests(unittest.TestCase):
    def test_vga_for_16(self):
        out = parse(make_xbin(1, 1, 16, 0, payload=[0x00, 0x00]))
        self.assertEqual((out["font_height"], out["height"]), (16, 16))

    def test_cga_for_8(self):
        out = parse(make_xbin(1, 1, 8, 0, payload=[0x00, 0x00]))
        self.assertEqual((out["font_height"], out["height"]), (8, 8))

    def test_non_standard_height_falls_back_to_cga(self):
        out = parse(make_xbin(1, 1, 12, 0, payload=[0x00, 0x00]))
        self.assertEqual((out["font_height"], out["height"]), (8, 8))
        cells = bytes([0x00, 0x00])
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 8, cells, CGA_FONT_8, CGA_PALETTE))

    def test_vga_font_used_for_16_without_custom_font(self):
        cells = bytes([0x41, 0x1F])
        out = parse(make_xbin(1, 1, 16, 0, payload=cells))
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 16, cells, VGA_FONT_16, CGA_PALETTE))


class PaletteTests(unittest.TestCase):
    def test_six_bit_palette_is_scaled(self):
        entries = [(0x03, 0x0B, 0x3F), (0x3F, 0x00, 0x20)] + [(0, 0, 0)] * 14
        palette8 = expand(entries)
        # Character 0 has an all-zero glyph in the stock CGA font, so the cell
        # is filled entirely with the background colour (palette entry 1).
        cells = bytes([0x00, 0x10])
        data = make_xbin(1, 1, 8, 0x01, palette=palette_bytes(entries),
                         payload=cells)
        out = parse(data)
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 8, cells, CGA_FONT_8, palette8))

    def test_palette_max_component(self):
        entries = [(0x3F, 0x3F, 0x3F)] + [(0, 0, 0)] * 15
        cells = bytes([0x00, 0x00])  # background palette entry 0
        data = make_xbin(1, 1, 8, 0x01, palette=palette_bytes(entries),
                         payload=cells)
        out = parse(data)
        white = (0xFC, 0xFC, 0xFC)
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 8, cells, CGA_FONT_8, [white] * 16))

    def test_without_palette_uses_cga(self):
        cells = bytes([0x41, 0x1F])
        data = make_xbin(1, 1, 8, 0, payload=cells)
        out = parse(data)
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 8, cells, CGA_FONT_8, CGA_PALETTE))


class CustomFontTests(unittest.TestCase):
    def _font(self, font_height, char, rows):
        font = bytearray(256 * font_height)
        font[char * font_height:char * font_height + len(rows)] = bytes(rows)
        return font

    def test_custom_font_height_12(self):
        font = self._font(12, 0x41, [0xFF, 0x80, 0x00, 0x00, 0x00, 0x00,
                                     0x00, 0x00, 0x00, 0x00, 0x00, 0xFF])
        cells = bytes([0x41, 0x0F])
        data = make_xbin(1, 1, 12, 0x02, font=font, payload=cells)
        out = parse(data)
        self.assertEqual((out["font_height"], out["height"]), (12, 12))
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 12, cells, bytes(font), CGA_PALETTE))

    def test_custom_font_with_palette_and_compression(self):
        entries = [(0x3F, 0x00, 0x00), (0x00, 0x3F, 0x00)] + [(0, 0, 0)] * 14
        font = self._font(9, 0x2A, [0xAA] * 9)
        # Type 3 packet: one (character, attribute) pair.
        payload = [0xC0, 0x2A, 0x10]
        cells = bytes([0x2A, 0x10])
        data = make_xbin(1, 1, 9, 0x07, palette=palette_bytes(entries),
                         font=font, payload=payload)
        out = parse(data)
        self.assertEqual((out["font_height"], out["height"]), (9, 9))
        self.assertTrue(out["compressed"])
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 9, cells, bytes(font), expand(entries)))


class CompressionTests(unittest.TestCase):
    def _parse(self, cols, rows, payload):
        font = bytes(256 * 8)
        data = make_xbin(cols, rows, 8, 0x06, font=font, payload=payload)
        return parse(data), font

    def _check(self, cols, rows, payload, cells):
        out, font = self._parse(cols, rows, payload)
        blank = bytes((rows * cols * 2) - len(cells))
        padded = cells + blank
        self.assertEqual(out["picture_crc32"],
                         expected_crc(cols, rows, 8, padded, font, CGA_PALETTE))

    def test_type0_raw_pairs(self):
        # header 0x01: type 0, count 2 -> two (char, attr) pairs.
        payload = [0x01, 0x41, 0x1F, 0x42, 0x2E]
        self._check(2, 1, payload, bytes([0x41, 0x1F, 0x42, 0x2E]))

    def test_type1_character_repeat(self):
        # header 0x41: type 1, count 2 -> one char, two attrs.
        payload = [0x41, 0x41, 0x1F, 0x2E]
        self._check(2, 1, payload, bytes([0x41, 0x1F, 0x41, 0x2E]))

    def test_type2_attribute_repeat(self):
        # header 0x82: type 2, count 3 -> three chars, one attr.
        payload = [0x82, 0x41, 0x42, 0x43, 0x1F]
        self._check(3, 1, payload, bytes([0x41, 0x1F, 0x42, 0x1F, 0x43, 0x1F]))

    def test_type3_repeated_pair(self):
        # header 0xC3: type 3, count 4 -> one (char, attr) repeated four times.
        payload = [0xC3, 0x41, 0x2E]
        self._check(4, 1, payload, bytes([0x41, 0x2E] * 4))

    def test_packets_concatenate(self):
        payload = [0xC0, 0x41, 0x1F,   # type 3, one cell
                   0x00, 0x42, 0x2E]   # type 0, one cell
        self._check(2, 1, payload, bytes([0x41, 0x1F, 0x42, 0x2E]))

    def test_truncated_tail_packet_is_ignored(self):
        # A complete type-3 packet followed by a type-0 header whose payload
        # is missing: the header must not be mistaken for cell data.
        payload = [0xC0, 0x41, 0x1F, 0x00]
        self._check(2, 1, payload, bytes([0x41, 0x1F]))

    def test_packet_overrun_is_clipped(self):
        # Claims four cells in a two-cell image; only the first two are kept.
        payload = [0xC3, 0x41, 0x2E]
        self._check(2, 1, payload, bytes([0x41, 0x2E] * 2))

    def test_example_stream_decodes_all_cells(self):
        # The bundled stream is  c3 41 2e  83 5f 42 43 44 45  00 :
        # four copies of (0x41, 0x2e), then four characters (0x5f..0x45)
        # sharing attribute 0x45, then an empty trailing packet.
        payload = [0xC3, 0x41, 0x2E, 0x83, 0x5F, 0x42, 0x43, 0x44, 0x45, 0x00]
        cells = bytes([0x41, 0x2E] * 4 + [0x5F, 0x45, 0x42, 0x45,
                                          0x43, 0x45, 0x44, 0x45])
        self._check(4, 2, payload, cells)

    def test_empty_payload_yields_blank_cells(self):
        out = parse(make_xbin(1, 1, 8, 0x04, payload=[0x00]))
        # Header 0x00 announces one raw pair but its payload is missing.
        self.assertEqual(out["picture_crc32"],
                         expected_crc(1, 1, 8, bytes(2), CGA_FONT_8, CGA_PALETTE))


class ExampleTests(unittest.TestCase):
    def test_banner_raw(self):
        with open("examples/banner_raw.xb", "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["cols"], out["rows"]), (4, 2))
        self.assertEqual(out["font_height"], 8)
        self.assertFalse(out["compressed"])
        self.assertRegex(out["picture_crc32"], r"^[0-9a-f]{8}$")

    def test_ansi_packed(self):
        with open("examples/ansi_packed.xb", "rb") as fh:
            out = parse(fh.read())
        self.assertEqual((out["cols"], out["rows"]), (4, 2))
        self.assertEqual(out["font_height"], 12)
        self.assertTrue(out["compressed"])
        self.assertEqual((out["width"], out["height"]), (32, 24))
        self.assertRegex(out["picture_crc32"], r"^[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
