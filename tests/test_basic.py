import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import histstat  # noqa: E402


class TestBasic(unittest.TestCase):
    def test_balanced_identical_pair(self):
        a = [0, 1, 0, 1]
        b = [0, 1, 0, 1]
        w = [1.0, 1.0, 1.0, 1.0]
        r = histstat.analyze(a, b, w, n_bins=2)
        self.assertAlmostEqual(r["h_a"], math.log(2.0), places=9)
        self.assertAlmostEqual(r["mi"], math.log(2.0), places=9)
        self.assertAlmostEqual(r["nmi"], 1.0, places=9)
        self.assertAlmostEqual(r["jsd"], 0.0, places=9)
        self.assertAlmostEqual(r["gini_a"], 0.5, places=9)
        self.assertAlmostEqual(r["n_eff"], 4.0, places=9)
        self.assertEqual(r["n_pos"], 4)


if __name__ == "__main__":
    unittest.main()
