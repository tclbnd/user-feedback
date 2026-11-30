import unittest
from pathlib import Path

from xwmakit.xwma import XwmaError, parse


class TestXwma(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.xwm")):
            res = parse(path.read_bytes())
            self.assertIn(res["codec"], ("wmav2", "wmapro"))
            self.assertIn("data_crc32", res)

    def test_reject_wave(self):
        with self.assertRaises(XwmaError):
            parse(b"RIFF\x20\x00\x00\x00WAVE" + b"\x00" * 24)


if __name__ == "__main__":
    unittest.main()
