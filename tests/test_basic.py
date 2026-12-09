import math
from pathlib import Path
import tempfile
import unittest

import ineqstat


class BasicInequalityTests(unittest.TestCase):
    def test_equal_values_single_group(self):
        rows = [
            0.0, 25.0, 1.0,
            0.0, 25.0, 1.0,
            0.0, 25.0, 1.0,
            0.0, 25.0, 1.0,
        ]
        res = ineqstat.audit(rows, epsilon=0.5)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 4)
        self.assertEqual(res["positive"], 4)
        self.assertEqual(res["active_groups"], 1)
        self.assertAlmostEqual(res["mean"], 25.0, places=9)
        self.assertAlmostEqual(res["theil_t"], 0.0, places=9)
        self.assertAlmostEqual(res["theil_l"], 0.0, places=9)
        self.assertAlmostEqual(res["atkinson"], 0.0, places=9)
        self.assertAlmostEqual(res["lorenz_deciles"][-1], 1.0, places=9)

    def test_file_roundtrip_two_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            ineqstat.generate(p, rows=60, groups=3, seed=7)
            res = ineqstat.audit_file(p, epsilon=0.5)
            self.assertTrue(res["ok"])
            self.assertEqual(res["n"], 60)
            self.assertGreater(res["gini"], 0.0)
            self.assertLess(res["gini"], 1.0)
            self.assertGreater(res["theil_t"], 0.0)
            self.assertGreater(res["atkinson"], 0.0)
            self.assertAlmostEqual(res["lorenz_deciles"][-1], 1.0, places=9)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, -5.0, 1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0, -1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0, 1.0], epsilon=1.0)


if __name__ == "__main__":
    unittest.main()
