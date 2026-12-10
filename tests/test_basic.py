import struct, tempfile, unittest
from pathlib import Path
from kendall import audit, audit_file


class BasicKendall(unittest.TestCase):
    def test_strictly_monotone(self):
        rep = audit([1.0, 2.0, 1.0, 2.0, 4.0, 1.0, 3.0, 6.0, 1.0], shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"], rep["unique_pairs"]), (True, 3, 3, 3))
        self.assertAlmostEqual(rep["tau_b"], 1.0, places=12)
        self.assertAlmostEqual(rep["somers_d"], 1.0, places=12)
        self.assertAlmostEqual(rep["concordant_share"], 2.0 / 3.0, places=12)
        self.assertAlmostEqual(rep["discordant_share"], 0.0, places=12)

    def test_file_roundtrip(self):
        blob = struct.pack("<8sQQddddddddd", b"KTAU01\0\0", 3, 0,
                           1.0, 6.0, 1.0, 2.0, 4.0, 1.0, 3.0, 2.0, 1.0)
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertEqual(rep["unique_pairs"], 3)
            self.assertAlmostEqual(rep["tau_b"], -1.0, places=12)
            self.assertAlmostEqual(rep["somers_d"], -1.0, places=12)
