import unittest
from pathlib import Path

from lmlm4kit.lmlm4 import Lmlm4Error, parse


class TestLmlm4(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.lmlm4")):
            res = parse(path.read_bytes())
            self.assertIn("video_crc32", res)

    def test_reject_empty(self):
        with self.assertRaises(Lmlm4Error):
            parse(b"")


if __name__ == "__main__":
    unittest.main()
