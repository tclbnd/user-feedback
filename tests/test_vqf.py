import unittest
from pathlib import Path

from vqfkit.vqf import VqfError, parse


class TestVqf(unittest.TestCase):
    def test_examples_basic(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.vqf")):
            res = parse(path.read_bytes())
            self.assertIn(res["version"], ("97012000", "00052200"))
            self.assertIn("packets_crc32", res)

    def test_reject_bad_magic(self):
        with self.assertRaises(VqfError):
            parse(b"NOT_TWINVQ" * 4)


if __name__ == "__main__":
    unittest.main()
