from pathlib import Path
import tempfile
import unittest

import kdestat


class BasicKdeTests(unittest.TestCase):
    def test_symmetric_unit_weights(self):
        rows = [
            -3.0, 1.0,
            -2.0, 1.0,
            -1.0, 1.0,
            0.0, 1.0,
            1.0, 1.0,
            2.0, 1.0,
            3.0, 1.0,
        ]
        res = kdestat.audit(rows, grid_size=33)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 7)
        self.assertEqual(res["positive"], 7)
        self.assertAlmostEqual(res["mean"], 0.0, places=9)
        self.assertGreater(res["bandwidth"], 0.0)
        self.assertGreater(res["grid_mass"], 0.9)
        self.assertLessEqual(res["grid_mass"], 1.05)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "w.bin"
            kdestat.generate(p, rows=120, seed=5)
            res = kdestat.audit_file(p, grid_size=32)
            self.assertTrue(res["ok"])
            self.assertEqual(res["n"], 120)
            self.assertGreater(res["roughness"], 0.0)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            kdestat.audit([1.0, -1.0])
        with self.assertRaises(ValueError):
            kdestat.audit([1.0, 1.0, 2.0, 1.0], grid_size=4)


if __name__ == "__main__":
    unittest.main()
