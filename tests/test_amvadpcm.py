import unittest
from pathlib import Path

from amvadpcmkit.amvadpcm import AmvAdpcmError, parse


class TestAmvAdpcm(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.amva")):
            res = parse(path.read_bytes())
            self.assertEqual(res["channels"], 1)
            self.assertIn("crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(AmvAdpcmError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
