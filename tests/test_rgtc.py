import pathlib
import struct
import unittest

from rgtckit.rgtc import RgtcError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


def pack_indices(indices):
    """Pack up to 16 3-bit block indices (little-endian 6-byte field)."""
    bits = 0
    for i, idx in enumerate(indices):
        bits |= idx << (3 * i)
    return bits.to_bytes(6, "little")


def block(e0, e1, indices):
    """Build an 8-byte RGTC block from endpoints and 16 texel indices."""
    return bytes([e0 & 0xFF, e1 & 0xFF]) + pack_indices(indices)


def const_block(endpoint):
    """8-byte block whose every texel references endpoint 0."""
    return block(endpoint, 0, [0] * 16)


def container(width, height, fmt_code, flags, payload):
    """Wrap block payload bytes in an RGTCIMG0 container."""
    return MAGIC + struct.pack("<IIHH", width, height, fmt_code, flags) + payload


MAGIC = b"RGTCIMG0"
BC4U, BC4S, BC5U, BC5S = 1, 2, 3, 4


class HeaderAndTruncationTests(unittest.TestCase):
    def test_reject_bad_magic(self):
        with self.assertRaises(RgtcError):
            parse(b"BADMAGIC" + b"\x00" * 20)

    def test_reject_short_header(self):
        with self.assertRaises(RgtcError):
            parse(MAGIC + b"\x00" * 11)
        with self.assertRaises(RgtcError):
            parse(b"")

    def test_reject_non_bytes(self):
        with self.assertRaises(RgtcError):
            parse("RGTCIMG0" + "\x00" * 12)

    def test_reject_zero_dimensions(self):
        good = MAGIC + struct.pack("<IIHH", 4, 4, BC4U, 0) + b"\x00" * 8
        self.assertEqual(parse(good)["pixels"], 16)
        for w, h in ((0, 4), (4, 0), (0, 0)):
            with self.assertRaises(RgtcError):
                parse(MAGIC + struct.pack("<IIHH", w, h, BC4U, 0) + b"\x00" * 8)

    def test_reject_unknown_format_code(self):
        with self.assertRaises(RgtcError):
            parse(MAGIC + struct.pack("<IIHH", 4, 4, 9, 0) + b"\x00" * 8)

    def test_reject_unknown_flags(self):
        with self.assertRaises(RgtcError):
            parse(MAGIC + struct.pack("<IIHH", 4, 4, BC5S, 2) + b"\x00" * 16)

    def test_normal_flag_rejected_for_bc4(self):
        for fmt in (BC4U, BC4S):
            with self.assertRaises(RgtcError):
                parse(MAGIC + struct.pack("<IIHH", 4, 4, fmt, 1)
                      + b"\x00" * 8)

    def test_truncated_payload_rejected(self):
        # 4x4 BC4 needs exactly 8 payload bytes.
        with self.assertRaises(RgtcError):
            parse(MAGIC + struct.pack("<IIHH", 4, 4, BC4U, 0) + b"\x00" * 7)
        # 5x3 BC4 needs 2x1 blocks = 16 payload bytes.
        with self.assertRaises(RgtcError):
            parse(MAGIC + struct.pack("<IIHH", 5, 3, BC4U, 0) + b"\x00" * 15)
        # BC5 4x4 needs 16 payload bytes (red block then green block).
        with self.assertRaises(RgtcError):
            parse(MAGIC + struct.pack("<IIHH", 4, 4, BC5S, 0) + b"\x00" * 15)

    def test_trailing_bytes_are_ignored(self):
        data = (MAGIC + struct.pack("<IIHH", 4, 4, BC4U, 0)
                + const_block(100) + b"\xde\xad\xbe\xef")
        result = parse(data)
        self.assertEqual(result["first_row"], [100] * 4)


def two_row_palette_blocks(e0, e1):
    """Two blocks exposing palette entries 0..3 then 4..7 on their top row.

    A block lays its 16 texel indices out row-major, so indices 4..7 live
    on the block's second row; two side-by-side blocks surface all eight
    palette entries on the first row of an 8x1 (2x1 block) image.
    """
    first = block(e0, e1, [0, 1, 2, 3] * 4)
    second = block(e0, e1, [4, 5, 6, 7] * 4)
    return first + second


class UnsignedBlockTests(unittest.TestCase):
    def test_eight_entry_palette_uses_truncated_integer_weights(self):
        # e0 > e1: full 8-entry palette; (6*240+20)//7 truncates toward 0.
        wide = parse(container(8, 1, BC4U, 0,
                               two_row_palette_blocks(240, 20)))
        self.assertEqual(wide["first_row"],
                         [240, 20, 208, 177, 145, 114, 82, 51])
        # The 4x4 container only exposes indices 0..3 on its first row.
        data = parse(container(4, 4, BC4U, 0,
                               block(240, 20, list(range(8)) + [0] * 8)))
        self.assertEqual(data["first_row"], [240, 20, 208, 177])

    def test_six_entry_palette_with_escape_values(self):
        # e0 <= e1: 6 interpolated entries, index 6 -> 0, index 7 -> 255.
        wide = parse(container(8, 1, BC4U, 0,
                               two_row_palette_blocks(10, 20)))
        self.assertEqual(wide["first_row"],
                         [10, 20, 12, 14, 16, 18, 0, 255])
        data = parse(container(4, 4, BC4U, 0,
                               block(10, 20, list(range(8)) + [0] * 8)))
        self.assertEqual(data["first_row"], [10, 20, 12, 14])

    def test_equal_endpoints_select_six_entry_mode(self):
        data = container(4, 4, BC4U, 0,
                         block(30, 30, [0, 1, 6, 7] * 4))
        self.assertEqual(parse(data)["first_row"], [30, 30, 0, 255])


class SignedBlockTests(unittest.TestCase):
    def test_eight_entry_snorm_float_interpolation(self):
        # Endpoints 127 (1.0) and 0 (0.0), exact float-domain weights.
        wide = parse(container(8, 1, BC4S, 0,
                               two_row_palette_blocks(0x7F, 0x00)))
        self.assertEqual(wide["first_row"],
                         [255, 128, 237, 219, 200, 182, 164, 146])

    def test_six_entry_snorm_palette_with_escape_values(self):
        # Endpoints -1 and +1 are ordered -1 <= +1, hence 6-entry mode;
        # index 6 -> -1.0 (uint8 0), index 7 -> +1.0 (uint8 255).
        wide = parse(container(8, 1, BC4S, 0,
                               two_row_palette_blocks(0xFF, 0x01)))
        self.assertEqual(wide["first_row"],
                         [126, 129, 127, 127, 128, 128, 0, 255])

    def test_reserved_minus_128_remapped_to_minus_127(self):
        # 6-entry mode, endpoint 0 is -128 which must decode like -127,
        # i.e. -1.0 -> uint8 0.
        data = container(4, 4, BC4S, 0, block(0x80, 0x00, [0] * 16))
        self.assertEqual(parse(data)["first_row"], [0, 0, 0, 0])
        # 8-entry mode: 0 > -128, the -128 endpoint is remapped to -127.
        data = container(4, 4, BC4S, 0, block(0x00, 0x80, [1] * 16))
        self.assertEqual(parse(data)["first_row"], [0, 0, 0, 0])

    def test_snorm_endpoint_mapping_extremes(self):
        data = container(4, 4, BC4S, 0, block(0x7F, 0x81, [0, 1] * 8))
        # +127 -> +1.0 -> 255; -127 -> -1.0 -> 0.
        self.assertEqual(parse(data)["first_row"], [255, 0, 255, 0])


class CroppingTests(unittest.TestCase):
    def test_non_multiple_of_four_dimensions_crop_row_wise(self):
        # 5x3 image => 2x1 blocks; constant value 200 everywhere. Every
        # visible pixel must be 200, with no padded-column bleed.
        payload = const_block(200) * 2
        result = parse(container(5, 3, BC4U, 0, payload))
        self.assertEqual(result["blocks_x"], 2)
        self.assertEqual(result["blocks_y"], 1)
        self.assertEqual(result["pixels"], 15)
        self.assertEqual(result["first_row"], [200] * 5)
        # CRC covers exactly width*height bytes (15), never the padded grid.
        self.assertEqual(len(result["picture_crc32"]), 8)

    def test_cropping_preserves_distinct_rows_and_columns(self):
        # Each texel equals its column index inside the block, so a 5-wide
        # image must show columns 0..3 then 0 again on row 0.
        idx = list(range(4)) * 4
        payload = block(10, 20, idx) * 2
        result = parse(container(5, 1, BC4U, 0, payload))
        self.assertEqual(result["first_row"], [10, 20, 12, 14, 10])

    def test_bc5_cropped_dimensions(self):
        # 9x7 BC5 => 3x2 blocks, 6 block pairs = 96 payload bytes.
        payload = (const_block(0) + const_block(0)) * 6
        result = parse(container(9, 7, BC5S, 0, payload))
        self.assertEqual((result["blocks_x"], result["blocks_y"]), (3, 2))
        self.assertEqual(result["pixels"], 63)
        self.assertEqual(len(result["first_row"]), 8)
        for pixel in result["first_row"]:
            self.assertEqual(pixel, [128, 128, 0])


class BC5NormalTests(unittest.TestCase):
    def test_raw_channels_have_zero_blue_when_flag_clear(self):
        payload = const_block(0) + const_block(0)
        result = parse(container(4, 4, BC5S, 0, payload))
        self.assertEqual(result["first_row"][0], [128, 128, 0])
        result_u = parse(container(4, 4, BC5U, 0,
                                   const_block(0) + const_block(0)))
        self.assertEqual(result_u["first_row"][0], [0, 0, 0])

    def test_signed_z_reconstruction_unit_and_zero(self):
        # r = g = 0.0 => z = 1.0 => blue 255 in the SNORM normal-map range.
        unit = parse(container(4, 4, BC5S, 1,
                               const_block(0) + const_block(0)))
        self.assertEqual(unit["first_row"][0], [128, 128, 255])
        # r = 1.0, g = 0.0 => z = 0.0 => blue 128 (SNORM zero).
        flat = parse(container(4, 4, BC5S, 1,
                               const_block(127) + const_block(0)))
        self.assertEqual(flat["first_row"], [[255, 128, 128]] * 4)

    def test_unsigned_z_reconstruction(self):
        unit = parse(container(4, 4, BC5U, 1,
                               const_block(0) + const_block(0)))
        self.assertEqual(unit["first_row"][0], [0, 0, 255])
        flat = parse(container(4, 4, BC5U, 1,
                               const_block(255) + const_block(0)))
        self.assertEqual(flat["first_row"], [[255, 0, 0]] * 4)

    def test_reconstructed_z_is_never_negative(self):
        # Endpoints beyond unit length after decoding must clamp to z = 0,
        # never produce NaN or a negative blue channel.
        data = parse(container(4, 4, BC5S, 1,
                               const_block(127) + const_block(127)))
        for pixel in data["first_row"]:
            self.assertGreaterEqual(pixel[2], 0)


class ExampleSmokeTests(unittest.TestCase):
    def test_examples_smoke(self):
        r1 = parse((EX / "grad_bc4u.rgtc").read_bytes())
        self.assertEqual(r1["format"], "BC4U")
        self.assertFalse(r1["signed"])
        self.assertEqual((r1["width"], r1["height"]), (4, 4))
        self.assertEqual((r1["blocks_x"], r1["blocks_y"]), (1, 1))
        self.assertEqual(r1["pixels"], 16)
        # Deterministic rendered output of the shipped gradient sample.
        self.assertEqual(r1["first_row"], [240, 208, 177, 145])
        self.assertEqual(r1["picture_crc32"], "e7f4777d")

        r2 = parse((EX / "normal_bc5s.rgtc").read_bytes())
        self.assertEqual(r2["format"], "BC5S")
        self.assertTrue(r2["signed"])
        self.assertEqual((r2["width"], r2["height"]), (9, 7))
        self.assertEqual((r2["blocks_x"], r2["blocks_y"]), (3, 2))
        self.assertEqual(r2["pixels"], 63)
        # flags == 0 in the sample: blue channel stays zero.
        self.assertTrue(all(p[2] == 0 for p in r2["first_row"]))
        self.assertEqual(r2["picture_crc32"], "ff99d60d")


if __name__ == "__main__":
    unittest.main()

