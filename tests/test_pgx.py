"""Unit tests for the PGX component-image decoder."""

import os
import struct
import unittest
import zlib

from pgxkit.pgx import PgxError, parse

EXAMPLES = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, "examples"
)


def gray8(values):
    """Normalized ``GRAY8`` buffer for a sequence of 0..255 samples."""
    return bytes(values)


def gray16(values):
    """Normalized little-endian ``GRAY16LE`` buffer for a sequence of samples."""
    return struct.pack("<%dH" % len(values), *values)


def crc(pixels):
    return "%08x" % zlib.crc32(pixels)


def unsigned_normalize(raw, depth, container_bits):
    """Reference normalization for unsigned samples of one container size."""
    mask = (1 << depth) - 1
    shift = container_bits - depth
    return [(value & mask) << shift for value in raw]


def signed_normalize(raw, depth, container_bits):
    """Reference normalization for two's-complement samples."""
    mask = (1 << depth) - 1
    half = 1 << (depth - 1)
    shift = container_bits - depth
    out = []
    for value in raw:
        value &= mask
        if value >= half:
            value -= 1 << depth
        out.append((value + half) << shift)
    return out


class HeaderParsingTests(unittest.TestCase):
    def test_basic_unsigned_8bit_ml(self):
        pix = bytes([10, 20, 30, 40])
        out = parse(b"PG ML +8 2 2\n" + pix)
        self.assertEqual(out["picture_crc32"], crc(pix))

    def test_header_field_whitespace_variants(self):
        pix = bytes([1, 2, 3, 4])
        headers = [
            b"PG ML + 8 2 2\n",
            b"PG ML +8 2 2\n",
            b"PG   ML    +8   2   2\n",
            b"PG\tML\t+8\t2\t2\n",
            b"  PG ML +8 2 2  \n",
            b"PG ML +8 2 2\r\n",
            b"PG ML +8 2 2\r",
        ]
        for header in headers:
            with self.subTest(header=header):
                out = parse(header + pix)
                self.assertEqual(out["picture_crc32"], crc(pix))
                self.assertEqual((out["width"], out["height"]), (2, 2))
                self.assertEqual(out["depth"], 8)
                self.assertFalse(out["signed"])

    def test_crlf_terminator_does_not_leak_into_payload(self):
        out = parse(b"PG LM +8 2 2\r\n" + bytes([7, 8, 9, 10]))
        self.assertEqual(out["first_pixel"], 7)
        self.assertEqual(out["last_pixel"], 10)

    def test_missing_sign_token_is_unsigned(self):
        out = parse(b"PG ML 8 2 2\n" + bytes([1, 2, 3, 4]))
        self.assertFalse(out["signed"])
        self.assertEqual(out["depth"], 8)

    def test_sign_detection(self):
        data = bytes(4)
        self.assertTrue(parse(b"PG ML -8 2 2\n" + data)["signed"])
        self.assertFalse(parse(b"PG ML +8 2 2\n" + data)["signed"])

    def test_both_byte_orders_reported(self):
        self.assertEqual(parse(b"PG ML +8 1 1\n\x00")["order"], "ML")
        self.assertEqual(parse(b"PG LM +8 1 1\n\x00")["order"], "LM")


class ByteOrderTests(unittest.TestCase):
    def test_ml_and_lm_16bit_agree(self):
        values = [0x0000, 0x0123, 0x0FFF, 0x0800]
        ml = struct.pack(">4H", *values)
        lm = struct.pack("<4H", *values)
        expected = crc(gray16(unsigned_normalize(values, 12, 16)))
        out_ml = parse(b"PG ML +12 2 2\n" + ml)
        out_lm = parse(b"PG LM +12 2 2\n" + lm)
        self.assertEqual(out_ml["picture_crc32"], expected)
        self.assertEqual(out_lm["picture_crc32"], expected)
        self.assertEqual(out_ml["picture_crc32"], out_lm["picture_crc32"])

    def test_lm_byte_swap_on_16bit(self):
        # 0x0102 big-endian vs little-endian must decode to the same sample.
        out_ml = parse(b"PG ML +9 1 1\n" + b"\x01\x02")
        out_lm = parse(b"PG LM +9 1 1\n" + b"\x02\x01")
        expected = (0x0102 << (16 - 9))
        self.assertEqual(out_ml["first_pixel"], expected)
        self.assertEqual(out_lm["first_pixel"], expected)

    def test_8bit_order_is_irrelevant(self):
        pix = bytes([3, 1, 4, 1, 5, 9])
        self.assertEqual(
            parse(b"PG ML +8 3 2\n" + pix)["picture_crc32"],
            parse(b"PG LM +8 3 2\n" + pix)["picture_crc32"],
        )


class BitDepthTests(unittest.TestCase):
    def test_one_byte_depths(self):
        for depth in range(1, 9):
            raw = bytes(range(16))
            expected = gray8(unsigned_normalize(raw, depth, 8))
            with self.subTest(depth=depth):
                out = parse(b"PG ML +%d 4 4\n" % depth + raw)
                self.assertEqual(out["depth"], depth)
                self.assertEqual(out["bpp"], 8)
                self.assertEqual(out["picture_crc32"], crc(expected))

    def test_two_byte_depths(self):
        values = [0x0000, 0x0001, 0x1234, 0xABCD, 0xFFFF, 0x0800, 0x000F, 0x00F0]
        raw = struct.pack(">8H", *values)
        for depth in range(9, 17):
            expected = gray16(unsigned_normalize(values, depth, 16))
            with self.subTest(depth=depth):
                out = parse(b"PG ML +%d 4 2\n" % depth + raw)
                self.assertEqual(out["depth"], depth)
                self.assertEqual(out["bpp"], 16)
                self.assertEqual(out["picture_crc32"], crc(expected))

    def test_high_bits_outside_depth_are_masked(self):
        # Depth 12 keeps only the low 12 bits of each 16-bit container.
        out = parse(b"PG ML +12 1 2\n" + struct.pack(">2H", 0xF000, 0x2000))
        self.assertEqual(out["first_pixel"], 0x0000)
        self.assertEqual(out["last_pixel"], 0x0000)

    def test_full_precision_16bit_roundtrip(self):
        values = [0, 1, 65534, 65535]
        out = parse(b"PG ML +16 2 2\n" + struct.pack(">4H", *values))
        self.assertEqual(out["picture_crc32"], crc(gray16(values)))

    def test_single_bit_depth(self):
        out = parse(b"PG ML +1 4 1\n" + bytes([0x00, 0x01, 0x02, 0x03]))
        self.assertEqual(out["first_pixel"], 0)
        self.assertEqual(out["last_pixel"], 0x80)  # 1 aligned to 8 bits
        self.assertEqual(out["bpp"], 8)

    def test_alignment_fills_container_range(self):
        # Full-scale 10-bit value must reach the top of the 16-bit container.
        out = parse(b"PG ML +10 2 1\n" + struct.pack(">2H", 0x0000, 0x03FF))
        self.assertEqual(out["first_pixel"], 0)
        self.assertEqual(out["last_pixel"], 0xFFC0)
        out = parse(b"PG ML +4 2 1\n" + bytes([0x00, 0x0F]))
        self.assertEqual(out["last_pixel"], 0xF0)


class SignedTests(unittest.TestCase):
    def test_signed_8bit_mapping(self):
        raw = bytes([0x00, 0x7F, 0x80, 0xFF])
        out = parse(b"PG ML -8 2 2\n" + raw)
        self.assertEqual(out["first_pixel"], 128)  # -128 biased by 128
        self.assertEqual(out["last_pixel"], 127)  # 127 biased by 128
        self.assertEqual(out["picture_crc32"], crc(gray8([128, 255, 0, 127])))

    def test_signed_4bit_uplift_to_gray8(self):
        # 4-bit two's-complement: -8..7 biased to 0..15, then << 4.
        raw = bytes([0x08, 0x0F, 0x00, 0x07])
        out = parse(b"PG ML -4 2 2\n" + raw)
        self.assertEqual(out["first_pixel"], 0x00)
        self.assertEqual(out["last_pixel"], 0xF0)
        self.assertEqual(out["picture_crc32"], crc(gray8([0x00, 0x70, 0x80, 0xF0])))

    def test_signed_10bit_mapping(self):
        raw_values = [0x0000, 0x0200, 0x01FF, 0x03FF, 0x0100, 0x0300]
        raw = struct.pack(">6H", *raw_values)
        expected = signed_normalize(raw_values, 10, 16)
        # Raw 0x0200 is -512 biased to 0; raw 0x01FF is -1 biased to 511.
        self.assertEqual([v >> 6 for v in expected], [512, 0, 1023, 511, 768, 256])
        out = parse(b"PG ML -10 3 2\n" + raw)
        self.assertTrue(out["signed"])
        self.assertEqual(out["first_pixel"], 512 << 6)
        self.assertEqual(out["last_pixel"], 256 << 6)
        self.assertEqual(out["picture_crc32"], crc(gray16(expected)))

    def test_signed_range_covers_full_unsigned_span(self):
        for depth in (1, 4, 8, 9, 10, 16):
            container = 8 if depth <= 8 else 16
            half = 1 << (depth - 1)
            mask = (1 << depth) - 1
            raw = [(-half) & mask, (half - 1) & mask]
            payload = struct.pack(
                ">2%s" % ("B" if container == 8 else "H"), *raw
            )
            with self.subTest(depth=depth):
                out = parse(b"PG ML -%d 2 1\n" % depth + payload)
                expected = signed_normalize(raw, depth, container)
                self.assertEqual(out["first_pixel"], expected[0])
                self.assertEqual(out["last_pixel"], expected[-1])
                self.assertEqual(out["first_pixel"], 0)
                self.assertEqual(
                    out["last_pixel"], ((1 << depth) - 1) << (container - depth)
                )


class ExampleFileTests(unittest.TestCase):
    def _load(self, name):
        with open(os.path.join(EXAMPLES, name), "rb") as fh:
            return fh.read()

    def test_gray12_ml(self):
        out = parse(self._load("gray12_ml.pgx"))
        self.assertEqual(
            {k: out[k] for k in ("order", "signed", "depth", "bpp", "width", "height")},
            {"order": "ML", "signed": False, "depth": 12, "bpp": 16, "width": 3, "height": 2},
        )
        samples = [0x0000, 0x0400, 0x0800, 0x0C00, 0x0FFF, 0x0200]
        expected = unsigned_normalize(samples, 12, 16)
        self.assertEqual(out["first_pixel"], 0)
        self.assertEqual(out["last_pixel"], 0x0200 << 4)
        self.assertEqual(out["picture_crc32"], crc(gray16(expected)))

    def test_signed10_lm(self):
        out = parse(self._load("signed10_lm.pgx"))
        self.assertEqual(
            {k: out[k] for k in ("order", "signed", "depth", "bpp", "width", "height")},
            {"order": "LM", "signed": True, "depth": 10, "bpp": 16, "width": 3, "height": 2},
        )
        raw = struct.unpack("<6H", self._load("signed10_lm.pgx").split(b"\n", 1)[1])
        expected = signed_normalize(raw, 10, 16)
        self.assertEqual(out["first_pixel"], 512 << 6)
        self.assertEqual(out["last_pixel"], 256 << 6)
        self.assertEqual(out["picture_crc32"], crc(gray16(expected)))


class ErrorTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(PgxError):
            parse(b"NOTPGX 8 2 2\n" + bytes(4))

    def test_bad_byte_order_token(self):
        with self.assertRaises(PgxError):
            parse(b"PG XX +8 1 1\n\x00")

    def test_zero_and_negative_dimensions(self):
        for header in (b"PG ML +8 0 1\n", b"PG ML +8 1 0\n"):
            with self.assertRaises(PgxError):
                parse(header)

    def test_depth_out_of_range(self):
        for depth in (0, 17, 32, 64):
            with self.assertRaises(PgxError):
                parse(b"PG ML +%d 1 1\n" % depth + bytes(8))

    def test_non_numeric_fields(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +x 1 1\n\x00")
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 one 1\n\x00")

    def test_extra_header_tokens(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 1 1 junk\n\x00")

    def test_truncated_payload(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 4 4\n" + bytes(15))

    def test_truncated_16bit_payload(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +12 2 2\n" + bytes(7))

    def test_trailing_data(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 1 1\n\x00\x00")

    def test_missing_header_terminator(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 1 1")

    def test_empty_input(self):
        with self.assertRaises(PgxError):
            parse(b"")

    def test_binary_garbage_without_newline(self):
        with self.assertRaises(PgxError):
            parse(bytes(range(256)))

    def test_overlong_header(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 " + b" " * 5000 + b"1 1\n\x00")

    def test_non_bytes_input(self):
        with self.assertRaises(TypeError):
            parse("PG ML +8 1 1\n\x00")

    def test_huge_dimensions_reported_as_truncated(self):
        with self.assertRaises(PgxError) as ctx:
            parse(b"PG ML +16 1000000 1000000\n" + bytes(2))
        self.assertIn("truncated", str(ctx.exception))

    def test_absurdly_long_numeric_fields(self):
        with self.assertRaises(PgxError):
            parse(b"PG ML +8 99999999999 1\n\x00")
        with self.assertRaises(PgxError):
            parse(b"PG ML +99999 1 1\n" + bytes(8))

    def test_whitespace_only_header(self):
        with self.assertRaises(PgxError):
            parse(b"   \n\x00")


class NormalizationConsistencyTests(unittest.TestCase):
    def test_ml_and_lm_crc_match_for_odd_by_sample_counts(self):
        for depth, container in ((9, "H"), (11, "H"), (12, "H"), (16, "H")):
            values = [(i * 37) & ((1 << depth) - 1) for i in range(1, 8)]
            ml = struct.pack(">%d%s" % (len(values), container), *values)
            lm = struct.pack("<%d%s" % (len(values), container), *values)
            with self.subTest(depth=depth):
                self.assertEqual(
                    parse(b"PG ML +%d 7 1\n" % depth + ml)["picture_crc32"],
                    parse(b"PG LM +%d 7 1\n" % depth + lm)["picture_crc32"],
                )

    def test_deterministic_across_repeated_calls(self):
        first = parse(b"PG LM +11 4 1\n" + bytes(range(8)))
        second = parse(b"PG LM +11 4 1\n" + bytes(range(8)))
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
