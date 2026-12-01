import unittest
from pathlib import Path

from sctkit.sct import SctError, parse


class TestSct(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.sct"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertIn("colorspace", res)
            self.assertEqual(len(res["picture_crc32"]), 8)

    def test_reject_bad_type(self):
        bad = bytearray(2048)
        bad[80:82] = b"LW"
        with self.assertRaises(SctError):
            parse(bytes(bad))


if __name__ == "__main__":
    unittest.main()
