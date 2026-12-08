import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ewmastat  # noqa: E402


class TestBasic(unittest.TestCase):
    def test_equal_timestamp_sample_stats(self):
        ts = [0.0, 0.0, 0.0, 0.0]
        xs = [1.0, 2.0, 3.0, 4.0]
        ys = [2.0, 4.0, 6.0, 8.0]
        r = ewmastat.ewm_summary(ts, xs, ys, half_life=5.0)
        self.assertAlmostEqual(r["mean_x"], 2.5, places=9)
        self.assertAlmostEqual(r["mean_y"], 5.0, places=9)
        self.assertAlmostEqual(r["var_x"], 5.0 / 3.0, places=9)
        self.assertAlmostEqual(r["cov_xy"], 10.0 / 3.0, places=9)
        self.assertAlmostEqual(r["corr_xy"], 1.0, places=9)
        self.assertAlmostEqual(r["n_eff"], 4.0, places=9)


if __name__ == "__main__":
    unittest.main()
