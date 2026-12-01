import unittest
from pathlib import Path

from cdxlkit.cdxl import CdxlError, parse


class TestCdxl(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.cdxl"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreaterEqual(res["frame_count"], 1)
            self.assertEqual(len(res["frames"]), res["frame_count"])
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_truncated_header(self):
        with self.assertRaises(CdxlError):
            parse(b"\x01\x00" * 8)


if __name__ == "__main__":
    unittest.main()
