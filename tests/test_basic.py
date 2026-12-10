import struct, tempfile, unittest
from pathlib import Path
from distcmp import audit, audit_file


class BasicDistCmp(unittest.TestCase):
    def test_separated_equal_weights(self):
        # Group 0 at 1.0, 2.0 (w=1 each); Group 1 at 3.0, 4.0 (w=1 each).
        # F0 - F1: at 1.0 -> 0.5, at 2.0 -> 1.0, at 3.0 -> 0.5, at 4.0 -> 0.0.
        # W1 = 0.5*1 + 1.0*1 + 0.5*1 = 2.0, span = 3.0, W1_norm = 2/3.
        rep = audit([1.0, 1.0, 0.0, 2.0, 1.0, 0.0, 3.0, 1.0, 1.0, 4.0, 1.0, 1.0], shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"], rep["unique_points"]), (True, 4, 4, 4))
        self.assertAlmostEqual(rep["weight_0"], 2.0, places=12)
        self.assertAlmostEqual(rep["weight_1"], 2.0, places=12)
        self.assertAlmostEqual(rep["ks_stat"], 1.0, places=12)
        self.assertAlmostEqual(rep["ks_at"], 2.0, places=12)
        self.assertAlmostEqual(rep["ks_signed"], 1.0, places=12)
        self.assertAlmostEqual(rep["w1_distance"], 2.0, places=12)
        self.assertAlmostEqual(rep["w1_normalized"], 2.0 / 3.0, places=12)

    def test_file_roundtrip_reversed_groups(self):
        blob = struct.pack(
            "<8sQQdddddddddddd",
            b"DCMP01\0\0", 4, 0,
            1.0, 1.0, 1.0,
            2.0, 1.0, 1.0,
            3.0, 1.0, 0.0,
            4.0, 1.0, 0.0,
        )
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertEqual(rep["unique_points"], 4)
            self.assertAlmostEqual(rep["ks_stat"], 1.0, places=12)
            self.assertAlmostEqual(rep["ks_at"], 2.0, places=12)
            self.assertAlmostEqual(rep["ks_signed"], -1.0, places=12)
            self.assertAlmostEqual(rep["w1_distance"], 2.0, places=12)
            self.assertAlmostEqual(rep["w1_normalized"], 2.0 / 3.0, places=12)
