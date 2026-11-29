import unittest
from pathlib import Path

from nuvkit.nuv import NuvError, parse


class TestNuv(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.nuv")):
            res = parse(path.read_bytes())
            self.assertIn(res["format"], ("nuppel", "mythtv"))
            self.assertIn("video_crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(NuvError):
            parse(b"INVALID_HEADER" * 8)


if __name__ == "__main__":
    unittest.main()
