import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import quantstat  # noqa: E402


class TestBasic(unittest.TestCase):
    def test_simple_uniform(self):
        xs = [1.0, 2.0, 3.0, 4.0, 5.0]
        ws = [1.0, 1.0, 1.0, 1.0, 1.0]
        res = quantstat.summarize(xs, ws, qs=(0.0, 0.5, 1.0), alpha=0.2)
        self.assertAlmostEqual(res["median"], 3.0, places=9)
        self.assertAlmostEqual(res["quantiles"][0], 1.0, places=9)
        self.assertAlmostEqual(res["quantiles"][2], 5.0, places=9)
        self.assertAlmostEqual(res["trimmed_mean"], 3.0, places=9)
        self.assertAlmostEqual(res["huber_loc"], 3.0, places=9)
        self.assertAlmostEqual(res["mad"], 1.4826 * 1.0, places=9)
        self.assertEqual(res["n_effective"], 5)


if __name__ == "__main__":
    unittest.main()
