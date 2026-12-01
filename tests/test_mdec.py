import unittest
from pathlib import Path

from mdeckit.mdec import MdecError, parse


class TestMdec(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.mdec"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["frame_count"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(MdecError):
            parse(b"BADMAGIC" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
