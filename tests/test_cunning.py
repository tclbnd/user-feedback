import unittest
from pathlib import Path

from cunningkit.cunning import CunningError, parse


class TestCunning(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.cung")):
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn("crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(CunningError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
