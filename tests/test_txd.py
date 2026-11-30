import unittest
from pathlib import Path

from txdkit.txd import TxdError, parse


class TestTxd(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.txd"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["width"], 0)
            self.assertGreater(res["height"], 0)
            self.assertGreaterEqual(res["texture_count"], 1)
            self.assertEqual(len(res["picture_crc32"]), 8)

    def test_reject_bad_section(self):
        with self.assertRaises(TxdError):
            parse(b"\x99\x00\x00\x00\x00\x00\x00\x00\xff\xff\x03\x18")


if __name__ == "__main__":
    unittest.main()
