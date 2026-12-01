import unittest
from pathlib import Path

from mtvkit.mtv import MtvError, parse


class TestMtv(unittest.TestCase):
    def test_standard_example_schema(self):
        ex = Path(__file__).resolve().parent.parent / "examples" / "standard_clip.mtv"
        res = parse(ex.read_bytes())
        self.assertEqual(res["width"], 16)
        self.assertEqual(res["height"], 8)
        self.assertIn("video_crc32", res)

    def test_reject_short_input(self):
        with self.assertRaises(MtvError):
            parse(b"AMV" + b"\x00" * 10)


if __name__ == "__main__":
    unittest.main()
