from pathlib import Path
import tempfile
import unittest

import anovastat


class BasicAnovaTests(unittest.TestCase):
    def test_unit_weights_three_groups(self):
        rows = [
            0.0, 10.0, 1.0,
            0.0, 12.0, 1.0,
            0.0, 14.0, 1.0,
            1.0, 20.0, 1.0,
            1.0, 22.0, 1.0,
            1.0, 24.0, 1.0,
            2.0, 30.0, 1.0,
            2.0, 32.0, 1.0,
            2.0, 34.0, 1.0,
        ]
        res = anovastat.audit(rows)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 9)
        self.assertEqual(res["positive"], 9)
        self.assertEqual(res["active_groups"], 3)
        self.assertAlmostEqual(res["grand_mean"], 22.0, places=9)
        self.assertAlmostEqual(res["var_total"], res["var_between"] + res["var_within"], places=9)
        self.assertGreater(res["f_classic"], 10.0)
        self.assertGreater(res["welch_f"], 10.0)
        self.assertGreater(res["max_pairwise_g"], 5.0)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            anovastat.generate(p, rows=90, groups=3, seed=9)
            res = anovastat.audit_file(p)
            self.assertTrue(res["ok"])
            self.assertEqual(res["n"], 90)
            self.assertGreater(res["eta_sq"], 0.0)
            self.assertLess(res["eta_sq"], 1.0)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            anovastat.audit([0.0, 1.0, 1.0, 0.0, 2.0, 1.0])
        with self.assertRaises(ValueError):
            anovastat.audit([0.0, 1.0, -1.0, 1.0, 2.0, 1.0])


if __name__ == "__main__":
    unittest.main()
