import tempfile
import unittest
from pathlib import Path
import struct

from tailstat import audit, audit_file


class TailStatBasics(unittest.TestCase):
    def test_symmetric_pair(self):
        got = audit([0.0, 1.0, 10.0, 1.0, 42.0, 0.0], alpha=0.25)
        self.assertEqual((got["n"], got["positive"]), (3, 2))
        self.assertEqual((got["q_low"], got["median"], got["q_high"]), (0.0, 5.0, 10.0))
        self.assertEqual((got["lower_cvar"], got["upper_cvar"]), (0.0, 10.0))
        self.assertAlmostEqual(got["trimmed_mean"], 5.0)
        self.assertAlmostEqual(got["winsor_std"], 5.0)

    def test_constant_binary(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = Path(folder) / "series.bin"
            path.write_bytes(struct.pack("<8sQQ4d", b"TAIL01\0\0", 2, 0, 7, 3, 7, 1))
            got = audit_file(path)
        self.assertEqual(got, audit([7, 3, 7, 1]))
        self.assertEqual((got["winsor_std"], got["winsor_skew"]), (0.0, None))

    def test_invalid_weight(self):
        with self.assertRaises(ValueError):
            audit([1, -2, 3, 1])


if __name__ == "__main__":
    unittest.main()
