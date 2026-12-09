import math
import unittest
from pathlib import Path

from geomstat import audit, audit_file


class GeomStatTest(unittest.TestCase):
    def test_weighted_pair(self):
        result = audit([1.0, 1.0, 4.0, 1.0], shard_rows=1)
        self.assertEqual((result["ok"], result["n"], result["positive"]), (True, 2, 2))
        self.assertAlmostEqual(result["arith_mean"], 2.5)
        self.assertAlmostEqual(result["geom_mean"], 2.0)
        self.assertAlmostEqual(result["harm_mean"], 1.6)
        self.assertAlmostEqual(result["log_sd"], math.log(2))
        self.assertAlmostEqual(result["gcv"], math.sqrt(math.expm1(math.log(2)**2)))

    def test_sample_matches_flat(self):
        sample = Path(__file__).resolve().parents[1] / "examples" / "sample.bin"
        expected = audit([2.0, 1.0, 3.0, 2.0, 8.0, 1.0, 10.0, 0.0])
        actual = audit_file(sample)
        self.assertEqual((actual["ok"], actual["n"], actual["positive"]), (True, 4, 3))
        for key in ("arith_mean", "geom_mean", "harm_mean", "log_sd", "gcv"):
            self.assertAlmostEqual(actual[key], expected[key])
