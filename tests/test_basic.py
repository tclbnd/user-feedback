import os
import struct
import tempfile
import unittest
from pathlib import Path

from rankcorr import audit, audit_file

TMP = "/private/tmp/zq-single-pilot-oo26mm52/N188/tmp"
os.makedirs(TMP, exist_ok=True)


class BasicRankCorr(unittest.TestCase):
    def test_strict_monotone_positive(self):
        rep = audit([1.0, 10.0, 1.0, 2.0, 20.0, 1.0, 3.0, 30.0, 1.0, 4.0, 40.0, 1.0], shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"], rep["unique_pairs"]), (True, 4, 4, 4))
        self.assertAlmostEqual(rep["effective_weight"], 4.0, places=12)
        self.assertAlmostEqual(rep["rho"], 1.0, places=12)
        self.assertAlmostEqual(rep["somers_d"], 1.0, places=12)
        self.assertAlmostEqual(rep["tie_correction_x"], 15.0 / 16.0, places=12)
        self.assertAlmostEqual(rep["tie_correction_y"], 15.0 / 16.0, places=12)

    def test_file_roundtrip_strict_reverse(self):
        blob = struct.pack(
            "<8sQQdddddddddddd",
            b"RKCR01\0\0", 4, 0,
            1.0, 40.0, 1.0,
            2.0, 30.0, 1.0,
            3.0, 20.0, 1.0,
            4.0, 10.0, 1.0,
        )
        with tempfile.TemporaryDirectory(dir=TMP) as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertEqual(rep["unique_pairs"], 4)
            self.assertAlmostEqual(rep["effective_weight"], 4.0, places=12)
            self.assertAlmostEqual(rep["rho"], -1.0, places=12)
            self.assertAlmostEqual(rep["somers_d"], -1.0, places=12)
