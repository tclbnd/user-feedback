from pathlib import Path
import unittest

from betastat import audit, audit_file


class BasicBeta(unittest.TestCase):
    def test_identical_returns(self):
        result = audit([1, 1, 1, 2, 2, 2, 4, 4, 1], shard_rows=2)
        self.assertEqual((result["ok"], result["n"], result["positive"]), (True, 3, 3))
        self.assertEqual(result["beta"], 1.0)
        self.assertEqual(result["alpha"], 0.0)
        self.assertEqual(result["tracking_error"], 0.0)
        self.assertIsNone(result["info_ratio"])
        self.assertEqual(result["downside_beta"], 1.0)

    def test_sample_file(self):
        sample = Path(__file__).resolve().parents[1] / "examples" / "sample.bin"
        result = audit_file(sample)
        self.assertAlmostEqual(result["beta"], 1.0)
        self.assertAlmostEqual(result["alpha"], 1.0)
        self.assertEqual(result["tracking_error"], 0.0)
        self.assertIsNone(result["info_ratio"])
