import unittest
from pathlib import Path

from fourxmkit.fourxm import FourxmError, parse


class TestFourxm(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.4xm")):
            res = parse(path.read_bytes())
            self.assertIn("frames", res)
            self.assertIn("audio_tracks", res)

    def test_reject_non_4xm(self):
        with self.assertRaises(FourxmError):
            parse(b"RIFF\x10\x00\x00\x00AVI " + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
