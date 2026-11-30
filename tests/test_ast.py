import unittest
from pathlib import Path

from astkit.ast import AstError, parse


class TestAst(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.ast"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn(res["codec"], ("adpcm_afc", "pcm_s16be_planar"))
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["streams"]), 1)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(AstError):
            parse(b"NOPE" + b"\x00" * 64)


if __name__ == "__main__":
    unittest.main()
