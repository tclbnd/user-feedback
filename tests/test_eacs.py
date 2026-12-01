import unittest
from pathlib import Path

from eacskit.eacs import EacsError, parse


class TestEacs(unittest.TestCase):
    def test_mono_example(self):
        ex = Path(__file__).resolve().parent.parent / "examples" / "eacs_mono.eacs"
        res = parse(ex.read_bytes())
        self.assertEqual(res["channels"], 1)
        self.assertEqual(res["sample_rate"], 22050)
        self.assertEqual(res["packets"], 1)
        self.assertGreater(res["samples"], 0)
        self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(EacsError):
            parse(b"BADEACS!" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
