from pathlib import Path
import tempfile
import unittest

import pcastat


class BasicPcaTests(unittest.TestCase):
    def test_small_orthogonal_axes(self):
        rows = [
            -2.0, -1.0, 1.0,
            -2.0,  1.0, 1.0,
             2.0, -1.0, 1.0,
             2.0,  1.0, 1.0,
        ]
        res = pcastat.audit(rows, 2, k=1)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 4)
        self.assertEqual(res["positive"], 4)
        self.assertAlmostEqual(res["eigenvalues"][0], 4.0, places=9)
        self.assertAlmostEqual(res["eigenvalues"][1], 1.0, places=9)
        self.assertAlmostEqual(res["total_variance"], 5.0, places=9)
        self.assertAlmostEqual(res["cumulative_k"], 0.8, places=9)
        self.assertAlmostEqual(res["reconstruction_mse"], 1.0, places=9)
        self.assertAlmostEqual(res["condition_number"], 4.0, places=9)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "s.bin"
            pcastat.generate(p, rows=60, features=4, seed=11)
            res = pcastat.audit_file(p, k=2)
            self.assertTrue(res["ok"])
            self.assertEqual(res["features"], 4)
            self.assertAlmostEqual(sum(res["explained_ratio"]), 1.0, places=9)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            pcastat.audit([1.0, 2.0, -1.0], 2, k=1)
        with self.assertRaises(ValueError):
            pcastat.audit([1.0, 2.0, 1.0], 2, k=3)


if __name__ == "__main__":
    unittest.main()
