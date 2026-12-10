import struct, tempfile, unittest
from pathlib import Path
from adstat import audit, audit_file


class BasicAdstat(unittest.TestCase):
    def test_separated_equal_weight(self):
        rep = audit([0.0, 1.0, 1.0, 0.0, 2.0, 1.0, 1.0, 3.0, 1.0, 1.0, 4.0, 1.0], shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"], rep["unique_values"]), (True, 4, 4, 4))
        self.assertAlmostEqual(rep["ks_dist"], 1.0, places=12)
        self.assertAlmostEqual(rep["cvm_stat"], 0.375, places=12)
        self.assertAlmostEqual(rep["ad_stat"], 5.0 / 3.0, places=12)
        self.assertAlmostEqual(rep["signed_area"], 0.5, places=12)

    def test_file_roundtrip(self):
        blob = struct.pack(
            "<8sQQdddddddddddd",
            b"ADST01\0\0", 4, 0,
            1.0, 1.0, 1.0,
            0.0, 2.0, 1.0,
            1.0, 3.0, 1.0,
            0.0, 4.0, 1.0,
        )
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertEqual(rep["unique_values"], 4)
            self.assertAlmostEqual(rep["ks_dist"], 0.5, places=12)
            self.assertAlmostEqual(rep["cvm_stat"], 0.125, places=12)
            self.assertAlmostEqual(rep["ad_stat"], 2.0 / 3.0, places=12)
            self.assertAlmostEqual(rep["signed_area"], -0.25, places=12)
