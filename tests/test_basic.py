import struct
import tempfile
import unittest
from pathlib import Path

from lmomentstat import audit, audit_file


class BasicLmoments(unittest.TestCase):
    def test_symmetric_three_points(self):
        rep = audit([0.0, 1.0, 2.0, 1.0, 4.0, 1.0], shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"]), (True, 3, 3))
        self.assertAlmostEqual(rep["l1"], 2.0, places=12)
        self.assertAlmostEqual(rep["l2"], 8.0 / 9.0, places=12)
        self.assertAlmostEqual(rep["l_skew"], 0.0, places=12)

    def test_file_roundtrip(self):
        blob = struct.pack("<8sQQdddddd", b"LMOM01\0\0", 3, 0, 0.0, 1.0, 2.0, 1.0, 4.0, 1.0)
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertAlmostEqual(rep["l1"], 2.0, places=12)
            self.assertAlmostEqual(rep["l2"], 8.0 / 9.0, places=12)
