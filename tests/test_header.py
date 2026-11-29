import struct
import unittest

from mspkit.msp import HEADER_SIZE, MspError, parse
from tests._helpers import make_header, make_v1, make_v2


class HeaderTests(unittest.TestCase):
    def test_rejects_file_shorter_than_header(self):
        for size in (0, 1, 4, 31):
            with self.subTest(size=size):
                with self.assertRaises(MspError):
                    parse(b"\x00" * size)

    def test_rejects_unknown_signature(self):
        blob = make_header(b"XXXX", 8, 1) + b"\x00"
        with self.assertRaises(MspError):
            parse(blob)

    def test_rejects_bad_checksum(self):
        blob = make_v1(8, 1, [0xFF], checksum=0x1234)
        with self.assertRaises(MspError) as ctx:
            parse(blob)
        self.assertIn("checksum", str(ctx.exception))

    def test_corrupting_one_word_fails_checksum(self):
        blob = bytearray(make_v1(8, 1, [0xFF]))
        # Flip a bit inside a printer field (offset 12), leaving size intact.
        blob[12] ^= 0x01
        with self.assertRaises(MspError):
            parse(bytes(blob))

    def test_zero_width_or_height_rejected(self):
        with self.assertRaises(MspError):
            parse(make_v1(0, 4, b""))
        with self.assertRaises(MspError):
            parse(make_v1(8, 0, b""))

    def test_v2_zero_dimensions_rejected(self):
        blob = make_header(b"LinS", 0, 1)
        with self.assertRaises(MspError):
            parse(blob)

    def test_aspect_fields_are_preserved(self):
        blob = make_v1(8, 1, [0x00], x_aspect=96, y_aspect=72)
        out = parse(blob)
        self.assertEqual(out["aspect"], [96, 72])

    def test_non_bytes_input_rejected(self):
        with self.assertRaises(MspError):
            parse("not bytes")
        # bytes-like inputs are accepted
        out = parse(memoryview(make_v1(8, 1, [0xFF])))
        self.assertEqual(out["version"], 1)

    def test_header_size_constant(self):
        self.assertEqual(HEADER_SIZE, 32)

    def test_trailing_bytes_are_ignored(self):
        # Extra junk past a complete valid v1 bitmap must not break parsing.
        blob = make_v1(8, 1, [0xAA]) + b"\x99" * 7
        out = parse(blob)
        self.assertEqual(out["white"], 4)


if __name__ == "__main__":
    unittest.main()
