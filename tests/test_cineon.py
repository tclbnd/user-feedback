import json
import pathlib
import struct
import subprocess
import sys
import unittest
import zlib

from cineonkit.cineon import CineonError, log_to_linear, parse

ROOT = pathlib.Path(__file__).resolve().parent.parent
EX = ROOT / "examples"

MAGIC = 0x802A5FD7


def make_codes(width, height):
    """Deterministic 10-bit RGB test pattern."""
    codes = []
    for y in range(height):
        row = []
        for x in range(width):
            row.append(
                (
                    (x * 97 + y * 31) & 0x3FF,
                    (x * 53 + y * 151 + 7) & 0x3FF,
                    (x * 11 + y * 229 + 300) & 0x3FF,
                )
            )
        codes.append(row)
    return codes


def pack_word(r, g, b, packing):
    if packing == 5:
        return (r << 22) | (g << 12) | (b << 2)
    if packing == 6:
        return (r << 20) | (g << 10) | b
    raise AssertionError(packing)


def build_cineon(
    width=4,
    height=3,
    codes=None,
    *,
    endian=">",
    packing=5,
    image_offset=2048,
    eol_padding=0,
    transfer="linear",
    file_size="auto",
    trailing=b"",
):
    """Assemble a synthetic Cineon file.

    ``file_size="auto"`` writes the final byte length, ``None`` writes zero.
    """
    if codes is None:
        codes = make_codes(width, height)
    assert len(codes) == height and all(len(row) == width for row in codes)

    buf = bytearray(image_offset + height * (width * 4 + eol_padding))
    struct.pack_into(endian + "I", buf, 0, MAGIC)
    struct.pack_into(endian + "I", buf, 4, image_offset)
    if file_size == "auto":
        file_size = image_offset + height * (width * 4 + eol_padding)
    struct.pack_into(endian + "I", buf, 20, file_size or 0)

    buf[192] = 0  # orientation
    buf[193] = 3  # channels

    designator_0 = 1 if transfer == "log" else 0
    for i in range(3):
        base = 196 + i * 28
        buf[base] = designator_0
        buf[base + 1] = i + 1
        buf[base + 2] = 10
        struct.pack_into(endian + "I", buf, base + 4, width)
        struct.pack_into(endian + "I", buf, base + 8, height)

    buf[680] = 0  # interleave
    buf[681] = packing
    buf[682] = 0  # signed
    buf[683] = 0  # sense
    struct.pack_into(endian + "I", buf, 684, eol_padding)

    word = struct.Struct(endian + "I")
    stride = width * 4 + eol_padding
    for y in range(height):
        for x in range(width):
            word.pack_into(
                buf, image_offset + y * stride + x * 4, pack_word(*codes[y][x], packing)
            )
        # Arbitrary filler that must be skipped.
        pad_at = image_offset + y * stride + width * 4
        buf[pad_at : pad_at + eol_padding] = b"\xAA" * eol_padding

    return bytes(buf) + trailing


def patch_u32(buf, offset, value, endian=">"):
    data = bytearray(buf)
    struct.pack_into(endian + "I", data, offset, value)
    return bytes(data)


class ExampleTests(unittest.TestCase):
    def test_slate_linear(self):
        r = parse((EX / "slate_linear.cin").read_bytes())
        self.assertEqual(r["width"], 6)
        self.assertEqual(r["height"], 4)
        self.assertEqual(r["channels"], 3)
        self.assertEqual(r["bits_per_pixel"], 10)
        self.assertEqual(r["transfer"], "linear")
        self.assertEqual(r["image_offset"], 2048)
        self.assertEqual(r["eol_padding"], 0)
        self.assertEqual(r["pixels"], 24)
        self.assertEqual(r["first_row"][0], [0, 0, 255])
        self.assertEqual(r["first_row"][1], [40, 7, 225])
        self.assertEqual(r["picture_crc32"], "b62d55bd")

    def test_negative_log(self):
        r = parse((EX / "negative_log.cin").read_bytes())
        self.assertEqual(r["transfer"], "log")
        self.assertEqual(r["first_row"][0], [0, 7, 112])
        self.assertEqual(r["picture_crc32"], "cf75417d")

    def test_cli_reports_examples(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "cineoninfo.py"),
                str(EX / "slate_linear.cin"),
                str(EX / "negative_log.cin"),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(
            [o["file"].rsplit("/", 1)[-1] for o in out],
            ["slate_linear.cin", "negative_log.cin"],
        )
        self.assertTrue(all("error" not in o for o in out))
        self.assertEqual(out[0]["picture_crc32"], "b62d55bd")
        self.assertEqual(out[1]["transfer"], "log")


class PackingAndLayoutTests(unittest.TestCase):
    def test_little_endian_equals_big_endian(self):
        codes = make_codes(5, 4)
        be = parse(build_cineon(5, 4, codes, endian=">"))
        le = parse(build_cineon(5, 4, codes, endian="<"))
        self.assertEqual(be["picture_crc32"], le["picture_crc32"])
        self.assertEqual(be["first_row"], le["first_row"])

    def test_right_justified_equals_left_justified(self):
        codes = make_codes(7, 3)
        left = parse(build_cineon(7, 3, codes, packing=5))
        right = parse(build_cineon(7, 3, codes, packing=6))
        self.assertEqual(left["picture_crc32"], right["picture_crc32"])
        self.assertEqual(left["first_row"], right["first_row"])

    def test_right_justified_little_endian(self):
        codes = make_codes(6, 3)
        be = parse(build_cineon(6, 3, codes, endian=">", packing=6))
        le = parse(build_cineon(6, 3, codes, endian="<", packing=6))
        self.assertEqual(be["picture_crc32"], le["picture_crc32"])

    def test_right_justified_decodes_low_bits(self):
        # 0x3FF in the low 10 bits must decode as 1023, not 0.
        r = parse(build_cineon(1, 1, [[(1023, 0, 0)]], packing=6, endian="<"))
        self.assertEqual(r["first_row"], [[255, 0, 0]])

    def test_variable_image_offset(self):
        codes = make_codes(4, 3)
        base = parse(build_cineon(4, 3, codes))
        shifted = parse(build_cineon(4, 3, codes, image_offset=2048 + 137))
        self.assertEqual(shifted["image_offset"], 2048 + 137)
        self.assertEqual(base["picture_crc32"], shifted["picture_crc32"])

    def test_eol_padding_skipped(self):
        codes = make_codes(5, 4)
        plain = parse(build_cineon(5, 4, codes))
        padded = parse(build_cineon(5, 4, codes, eol_padding=12))
        self.assertEqual(padded["eol_padding"], 12)
        self.assertEqual(plain["picture_crc32"], padded["picture_crc32"])

    def test_eol_padding_little_endian(self):
        codes = make_codes(3, 2)
        r = parse(build_cineon(3, 2, codes, endian="<", eol_padding=4))
        expected = [[round(c * 255 / 1023) for c in px] for px in codes[0]]
        self.assertEqual(r["first_row"], expected)

    def test_trailing_bytes_ignored(self):
        codes = make_codes(4, 2)
        plain = parse(build_cineon(4, 2, codes))
        extra = parse(build_cineon(4, 2, codes, trailing=b"junk" * 9))
        self.assertEqual(plain["picture_crc32"], extra["picture_crc32"])

    def test_first_row_capped_at_eight_pixels(self):
        r = parse(build_cineon(12, 1))
        self.assertEqual(len(r["first_row"]), 8)
        self.assertEqual(r["pixels"], 12)


class TransferTests(unittest.TestCase):
    def test_linear_quantization(self):
        r = parse(build_cineon(1, 1, [[(0, 512, 1023)]]))
        self.assertEqual(r["transfer"], "linear")
        self.assertEqual(r["first_row"], [[0, 128, 255]])

    def test_log_reference_white_is_unity(self):
        self.assertAlmostEqual(log_to_linear(685), 1.0, places=12)

    def test_log_curve_monotonic(self):
        values = [log_to_linear(c) for c in range(0, 1024, 16)]
        self.assertEqual(values, sorted(values))
        self.assertLess(values[0], 0.0)
        self.assertGreater(values[-1], 1.0)

    def test_log_quantization(self):
        r = parse(build_cineon(1, 1, [[(0, 512, 1023)]], transfer="log"))
        expected = []
        for code in (0, 512, 1023):
            v = log_to_linear(code)
            expected.append(0 if v <= 0 else 255 if v >= 1 else int(round(v * 255)))
        self.assertEqual(r["transfer"], "log")
        self.assertEqual(r["first_row"], [expected])

    def test_log_and_linear_differ(self):
        codes = [[(200, 400, 600)]]
        lin = parse(build_cineon(1, 1, codes))
        log = parse(build_cineon(1, 1, codes, transfer="log"))
        self.assertNotEqual(lin["picture_crc32"], log["picture_crc32"])


class HeaderValidationTests(unittest.TestCase):
    def setUp(self):
        self.good = build_cineon(4, 2)

    def assertRejects(self, data):
        with self.assertRaises(CineonError):
            parse(data)

    def test_non_bytes_input(self):
        self.assertRejects("not bytes")

    def test_short_file(self):
        self.assertRejects(self.good[:2047])

    def test_bad_magic(self):
        self.assertRejects(b"\x00" * len(self.good))

    def test_magic_with_other_byte_order(self):
        self.assertRejects(patch_u32(self.good, 0, 0x12345678))

    def test_image_offset_below_header(self):
        self.assertRejects(patch_u32(self.good, 4, 1024))

    def test_image_offset_beyond_eof(self):
        self.assertRejects(patch_u32(self.good, 4, len(self.good) + 1))

    def test_declared_file_size_too_large(self):
        self.assertRejects(patch_u32(self.good, 20, len(self.good) + 1))

    def test_declared_file_size_zero_allowed(self):
        r = parse(patch_u32(self.good, 20, 0))
        self.assertEqual(r["width"], 4)

    def test_declared_file_size_smaller_allowed(self):
        r = parse(patch_u32(self.good, 20, 2048))
        self.assertEqual(r["pixels"], 8)

    def test_truncated_payload(self):
        self.assertRejects(self.good[:-1])

    def test_truncated_payload_with_eol_padding(self):
        self.assertRejects(build_cineon(4, 2, eol_padding=8)[:-1])

    def test_bad_orientation(self):
        data = bytearray(self.good)
        data[192] = 1
        self.assertRejects(bytes(data))

    def test_bad_channel_count(self):
        data = bytearray(self.good)
        data[193] = 4
        self.assertRejects(bytes(data))

    def test_bad_interleave(self):
        data = bytearray(self.good)
        data[680] = 1
        self.assertRejects(bytes(data))

    def test_unsupported_packing(self):
        data = bytearray(self.good)
        data[681] = 4
        self.assertRejects(bytes(data))

    def test_signed_pixels_rejected(self):
        data = bytearray(self.good)
        data[682] = 1
        self.assertRejects(bytes(data))

    def test_negative_sense_rejected(self):
        data = bytearray(self.good)
        data[683] = 1
        self.assertRejects(bytes(data))

    def test_bad_bits_per_pixel(self):
        data = bytearray(self.good)
        data[196 + 28 + 2] = 12
        self.assertRejects(bytes(data))

    def test_inconsistent_transfer_designators(self):
        data = bytearray(self.good)
        data[196 + 28] = 1  # channel 1 log while channel 0 is linear
        self.assertRejects(bytes(data))

    def test_unknown_transfer_designator(self):
        for i in range(3):
            data = bytearray(self.good)
            data[196 + 28 * i] = 2
            self.assertRejects(bytes(data))

    def test_inconsistent_width(self):
        data = bytearray(self.good)
        struct.pack_into(">I", data, 196 + 28 + 4, 5)
        self.assertRejects(bytes(data))

    def test_inconsistent_height(self):
        data = bytearray(self.good)
        struct.pack_into(">I", data, 196 + 2 * 28 + 8, 9)
        self.assertRejects(bytes(data))

    def test_zero_width(self):
        data = bytearray(self.good)
        for i in range(3):
            struct.pack_into(">I", data, 196 + 28 * i + 4, 0)
        self.assertRejects(bytes(data))

    def test_zero_height(self):
        data = bytearray(self.good)
        for i in range(3):
            struct.pack_into(">I", data, 196 + 28 * i + 8, 0)
        self.assertRejects(bytes(data))

    def test_bad_channel_order(self):
        data = bytearray(self.good)
        data[196 + 1] = 3
        data[196 + 2 * 28 + 1] = 2
        self.assertRejects(bytes(data))

    def test_little_endian_header_validation(self):
        data = bytearray(build_cineon(4, 2, endian="<"))
        struct.pack_into("<I", data, 20, len(data) + 5)
        self.assertRejects(bytes(data))


class CrcTests(unittest.TestCase):
    def test_crc_matches_rendered_bytes(self):
        r = parse(build_cineon(2, 1, [[(0, 0, 0), (1023, 1023, 1023)]]))
        expected = zlib.crc32(bytes([0, 0, 0, 255, 255, 255]))
        self.assertEqual(r["picture_crc32"], f"{expected:08x}")


if __name__ == "__main__":
    unittest.main()
