import unittest
from pathlib import Path

from earadpcmkit.earadpcm import EarAdpcmError, parse


class TestEarAdpcm(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.ear"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["variant"], ("r1", "r2", "r3"))
            self.assertIn(res["channels"], (1, 2))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(EarAdpcmError):
            parse(b"NOT_EAR!" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
