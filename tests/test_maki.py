import unittest
from pathlib import Path

from makikit.maki import MakiError, parse


class TestMaki(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.mag"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["width"], 0)
            self.assertGreater(res["height"], 0)
            self.assertEqual(len(res["picture_crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(MakiError):
            parse(b"NOTMAKI!" + b"\x00" * 64)


if __name__ == "__main__":
    unittest.main()
