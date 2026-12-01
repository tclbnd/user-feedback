import unittest
from pathlib import Path

from g722kit.g722 import G722Error, parse


class TestG722(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.g722"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertEqual(res["sample_rate"], 16000)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(G722Error):
            parse(b"NOTG722!" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
