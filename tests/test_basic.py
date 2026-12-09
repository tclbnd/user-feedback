import struct
import tempfile
import unittest
from pathlib import Path

from isostat import audit, audit_file


class BasicIso(unittest.TestCase):
    def test_already_monotone(self):
        pts = [1.0, 1.0, 1.0, 2.0, 3.0, 2.0, 3.0, 5.0, 1.0]
        rep = audit(pts, shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"], rep["blocks"]), (True, 3, 3, 3))
        self.assertAlmostEqual(rep["rmse"], 0.0, places=12)
        self.assertAlmostEqual(rep["r2"], 1.0, places=12)
        self.assertAlmostEqual(rep["fit_min"], 1.0, places=12)
        self.assertAlmostEqual(rep["fit_max"], 5.0, places=12)

    def test_file_roundtrip(self):
        blob = struct.pack("<8sQQddddddddd", b"ISOR01\0\0", 3, 0,
                           1.0, 1.0, 1.0, 2.0, 3.0, 2.0, 3.0, 5.0, 1.0)
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertEqual(rep["blocks"], 3)
            self.assertAlmostEqual(rep["rmse"], 0.0, places=12)
