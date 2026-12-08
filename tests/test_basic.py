import array
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ewmastat  # noqa: E402


def reference(ts, xs, ys, half_life):
    """Direct batch definition with compensated summation."""
    T = float(ts[-1])
    ws = [2.0 ** (-(T - float(t)) / float(half_life)) for t in ts]
    W = math.fsum(ws)
    W2 = math.fsum(w * w for w in ws)
    mx = math.fsum(w * x for w, x in zip(ws, xs)) / W
    my = math.fsum(w * y for w, y in zip(ws, ys)) / W
    Cxx = math.fsum(w * (x - mx) ** 2 for w, x in zip(ws, xs))
    Cyy = math.fsum(w * (y - my) ** 2 for w, y in zip(ws, ys))
    Cxy = math.fsum(w * (x - mx) * (y - my) for w, x, y in zip(ws, xs, ys))
    denom = W - W2 / W
    if denom <= 1e-15 * W:
        vx = vy = cxy = corr = 0.0
    else:
        vx, vy, cxy = Cxx / denom, Cyy / denom, Cxy / denom
        corr = cxy / math.sqrt(vx * vy) if vx > 0 and vy > 0 else 0.0
    return dict(mean_x=mx, mean_y=my, var_x=max(vx, 0.0), var_y=max(vy, 0.0),
                cov_xy=cxy, corr_xy=corr, n_eff=max(W * W / W2, 1.0))


class TestBaseline(unittest.TestCase):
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

    def test_single_sample_is_degenerate(self):
        r = ewmastat.ewm_summary([3.0], [7.0], [-1.0], half_life=2.0)
        self.assertEqual(r["var_x"], 0.0)
        self.assertEqual(r["var_y"], 0.0)
        self.assertEqual(r["corr_xy"], 0.0)
        self.assertEqual(r["n_eff"], 1.0)
        self.assertEqual(r["mean_x"], 7.0)


class TestNumericalStability(unittest.TestCase):
    def test_huge_baseline_no_negative_variance(self):
        n = 40
        ts = [i * 0.5 for i in range(n)]
        xs = [1e10 + (i % 3) for i in range(n)]
        ys = [1e10 + (i % 5) for i in range(n)]
        r = ewmastat.ewm_summary(ts, xs, ys, half_life=10.0)
        self.assertGreaterEqual(r["var_x"], 0.0)
        self.assertGreaterEqual(r["var_y"], 0.0)
        ref = reference(ts, [x - 1e10 for x in xs], [y - 1e10 for y in ys], 10.0)
        self.assertAlmostEqual(r["var_x"], ref["var_x"], delta=1e-9 * ref["var_x"] + 1e-12)
        self.assertAlmostEqual(r["var_y"], ref["var_y"], delta=1e-9 * ref["var_y"] + 1e-12)

    def test_huge_baseline_matches_shifted_reference(self):
        ts = [0.0, 0.5, 1.1, 1.9, 2.4, 3.0]
        xs = [1e10 + v for v in (1, 2, 3, 4, 5, 6)]
        ys = [1e10 + v for v in (2, 4, 6, 8, 10, 12)]
        r = ewmastat.ewm_summary(ts, xs, ys, half_life=2.0)
        ref = reference(ts, [v - 1e10 for v in xs], [v - 1e10 for v in ys], 2.0)
        self.assertGreater(r["var_x"], 0.0)
        self.assertAlmostEqual(r["corr_xy"], ref["corr_xy"], places=9)
        self.assertAlmostEqual(r["cov_xy"], ref["cov_xy"], delta=1e-9 * abs(ref["cov_xy"]) + 1e-12)

    def test_huge_gap_recovers_single_point(self):
        r = ewmastat.ewm_summary([0.0, 1e200, 2e200],
                                 [1.0, 1000.0, 1000.0],
                                 [1.0, 1000.0, 1000.0], half_life=1.0)
        self.assertAlmostEqual(r["mean_x"], 1000.0, places=6)
        self.assertEqual(r["var_x"], 0.0)
        self.assertEqual(r["corr_xy"], 0.0)
        self.assertAlmostEqual(r["n_eff"], 1.0, places=12)
        for v in r.values():
            self.assertTrue(math.isfinite(v))

    def test_equal_timestamp_burst_is_unbiased(self):
        r = ewmastat.ewm_summary([5.0] * 4, [1.0, 2.0, 3.0, 4.0],
                                 [2.0, 4.0, 6.0, 8.0], half_life=5.0)
        self.assertAlmostEqual(r["var_x"], 5.0 / 3.0, places=12)
        self.assertAlmostEqual(r["n_eff"], 4.0, places=12)
        self.assertAlmostEqual(r["corr_xy"], 1.0, places=12)


class TestInvariances(unittest.TestCase):
    TS = [0.0, 0.25, 0.25, 1.0, 1.7, 3.5]
    XS = [1.0, 2.5, -1.0, 3.0, 0.5, 2.0]
    YS = [2.0, 1.0, 4.0, -2.0, 3.0, 5.0]
    HL = 1.3

    def _base(self):
        return ewmastat.ewm_summary(self.TS, self.XS, self.YS, self.HL)

    def test_time_translation_invariance(self):
        base = self._base()
        for off in (1e6, 1e9, 1e10):
            r = ewmastat.ewm_summary([t + off for t in self.TS], self.XS, self.YS, self.HL)
            for k in base:
                self.assertAlmostEqual(r[k], base[k], delta=1e-6 * max(1.0, abs(base[k])))

    def test_time_unit_and_half_life_scaling_invariance(self):
        base = self._base()
        for s in (1e-3, 3.7, 1000.0):
            r = ewmastat.ewm_summary([t * s for t in self.TS], self.XS, self.YS, self.HL * s)
            for k in base:
                self.assertAlmostEqual(r[k], base[k], delta=1e-9 * max(1.0, abs(base[k])))

    def test_affine_equivariance(self):
        base = self._base()
        ax, bx = 3.0, -2.0
        ay, by = -5.0, 2.0
        xs = [ax + bx * x for x in self.XS]
        ys = [ay + by * y for y in self.YS]
        r = ewmastat.ewm_summary(self.TS, xs, ys, self.HL)
        self.assertAlmostEqual(r["mean_x"], ax + bx * base["mean_x"], places=10)
        self.assertAlmostEqual(r["var_x"], bx * bx * base["var_x"], places=10)
        self.assertAlmostEqual(r["var_y"], by * by * base["var_y"], places=10)
        self.assertAlmostEqual(r["cov_xy"], bx * by * base["cov_xy"], places=10)
        self.assertAlmostEqual(r["corr_xy"], (bx * by) / abs(bx * by) * base["corr_xy"], places=10)
        self.assertAlmostEqual(r["n_eff"], base["n_eff"], places=10)


class TestValidation(unittest.TestCase):
    def _assert(self, fn):
        with self.assertRaises(ValueError):
            fn()

    def test_rejects_bad_inputs(self):
        self._assert(lambda: ewmastat.ewm_summary([], [], [], 1.0))
        self._assert(lambda: ewmastat.ewm_summary([0, 1], [1.0], [1.0, 2.0], 1.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, float("nan")], [1.0, 2.0], [1.0, 2.0], 1.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 1.0], [1.0, float("inf")], [1.0, 2.0], 1.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 1.0], [1.0, 2.0], [1.0, float("nan")], 1.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 2.0, 1.0], [1.0, 2.0, 3.0], [1.0, 2.0, 3.0], 1.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 1.0], [1.0, 2.0], [1.0, 2.0], 0.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 1.0], [1.0, 2.0], [1.0, 2.0], -1.0))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 1.0], [1.0, 2.0], [1.0, 2.0], float("nan")))
        self._assert(lambda: ewmastat.ewm_summary([0.0, 1.0], [1.0, 2.0], [1.0, 2.0], float("inf")))


class TestBufferTypes(unittest.TestCase):
    def test_list_array_memoryview_agree(self):
        ts, xs, ys = [0.0, 0.5, 1.2], [1.0, 2.0, 4.0], [2.0, 1.0, -3.0]
        a = ewmastat.ewm_summary(ts, xs, ys, 1.0)
        b = ewmastat.ewm_summary(array.array("d", ts), array.array("d", xs),
                                 array.array("d", ys), 1.0)
        c = ewmastat.ewm_summary(memoryview(array.array("d", ts)),
                                 memoryview(array.array("d", xs)),
                                 memoryview(array.array("d", ys)), 1.0)
        for k in a:
            self.assertAlmostEqual(a[k], b[k], places=12)
            self.assertAlmostEqual(b[k], c[k], places=12)


if __name__ == "__main__":
    unittest.main()
