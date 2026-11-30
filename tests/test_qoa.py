import unittest
from pathlib import Path

from qoakit.qoa import QoaError, parse


class TestQoa(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.qoa"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertGreater(res["channels"], 0)
            self.assertGreater(res["sample_rate"], 0)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_invalid_magic(self):
        with self.assertRaises(QoaError):
            parse(b"NOPE" + b"\x00" * 24)


if __name__ == "__main__":
    unittest.main()
