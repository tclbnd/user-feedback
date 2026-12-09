import struct
import tempfile
import unittest
from pathlib import Path

from expreg import audit, audit_file


class BasicExpReg(unittest.TestCase):
    def test_collinear_fit(self):
        pts = [1.0, 3.0, 1.0, 2.0, 5.0, 2.0, 3.0, 7.0, 1.0]
        rep = audit(pts, tau=0.9, shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"]), (True, 3, 3))
        self.assertAlmostEqual(rep["tau"], 0.9, places=12)
        self.assertAlmostEqual(rep["slope"], 2.0, places=12)
        self.assertAlmostEqual(rep["intercept"], 1.0, places=12)
        self.assertAlmostEqual(rep["expectile_loss"], 0.0, places=12)
        self.assertAlmostEqual(rep["pseudo_r2"], 1.0, places=12)
        self.assertAlmostEqual(rep["upper_weight_share"], 0.0, places=12)

    def test_file_roundtrip(self):
        blob = struct.pack(
            "<8sQQddddddddd",
            b"EXPR01\0\0", 3, 0,
            1.0, 3.0, 1.0,
            2.0, 5.0, 2.0,
            3.0, 7.0, 1.0,
        )
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp, tau=0.9)
            self.assertAlmostEqual(rep["slope"], 2.0, places=12)
            self.assertAlmostEqual(rep["intercept"], 1.0, places=12)
            self.assertAlmostEqual(rep["expectile_loss"], 0.0, places=12)
