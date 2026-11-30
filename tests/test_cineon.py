import pathlib
import unittest

from cineonkit.cineon import CineonError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class CineonTests(unittest.TestCase):
    def test_examples_smoke(self):
        r1 = parse((EX / "slate_linear.cin").read_bytes())
        self.assertEqual(r1["channels"], 3)
        self.assertEqual(r1["bits_per_pixel"], 10)
        self.assertEqual(r1["pixels"], r1["width"] * r1["height"])
        self.assertIn("picture_crc32", r1)

        r2 = parse((EX / "negative_log.cin").read_bytes())
        self.assertEqual(r2["channels"], 3)
        self.assertEqual(r2["pixels"], r2["width"] * r2["height"])
        self.assertIn("picture_crc32", r2)

    def test_reject_bad_magic(self):
        with self.assertRaises(CineonError):
            parse(b"\x00" * 2048)


if __name__ == "__main__":
    unittest.main()
