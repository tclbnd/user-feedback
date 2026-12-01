import unittest
from pathlib import Path

from bfwavkit.bfwav import BfwavError, parse


class TestBfwav(unittest.TestCase):
    def test_wiiu_mono_pcm16_example(self):
        ex = Path(__file__).resolve().parent.parent / "examples" / "wiiu_mono_pcm16.bfwav"
        res = parse(ex.read_bytes())
        self.assertEqual(res["endian"], "big")
        self.assertEqual(res["codec"], "pcm16")
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 32000)
        self.assertGreater(res["samples"], 0)
        self.assertEqual(len(res["streams"]), 1)

    def test_reject_bad_magic(self):
        with self.assertRaises(BfwavError):
            parse(b"NOTF" + b"\x00" * 64)


if __name__ == "__main__":
    unittest.main()
