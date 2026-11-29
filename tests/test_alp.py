import unittest
from pathlib import Path

from alpkit.alp import AlpError, parse


class TestAlp(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.alp")):
            res = parse(path.read_bytes())
            self.assertIn(res["variant"], ("tun", "pcm"))
            self.assertIn("crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(AlpError):
            parse(b"NOPE" + b"\x00" * 20)


if __name__ == "__main__":
    unittest.main()
