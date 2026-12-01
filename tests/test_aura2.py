import unittest
from pathlib import Path

from aura2kit.aura2 import Aura2Error, parse


class TestAura2(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.au2"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["frame_count"], 0)
            self.assertEqual(res["width"] % 4, 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(Aura2Error):
            parse(b"BADMAGIC" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
