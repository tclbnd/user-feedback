import unittest
from pathlib import Path

from swfadpcmkit.swfadpcm import SwfAdpcmError, parse


class TestSwfAdpcm(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.swfa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn(res["code_bits"], (2, 3, 4, 5))
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(SwfAdpcmError):
            parse(b"NOTASWFA" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
