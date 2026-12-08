import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import robreg


def truth(cols):
    return [(-1) ** j * (0.75 + 0.125 * (j % 7)) for j in range(cols)]


class InvarianceTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.core = robreg.load_core()

    def make(self, name="data.bin", rows=4000, cols=6, seed=7, **kwargs):
        path = self.dir / name
        robreg.generate(path, rows, cols, seed, **kwargs)
        return path

    def fit(self, path, shards=1, delta=0.0, max_iter=50):
        (rows, cols, intercept, coef, r2, rmse, residual_mean,
         iterations, converged) = robreg.fit(self.core, path, shards, delta, max_iter)
        return dict(rows=rows, cols=cols, intercept=intercept, coef=coef, r2=r2,
                    rmse=rmse, residual_mean=residual_mean,
                    iterations=iterations, converged=converged)

    def assertCloseList(self, actual, expected, places=None, delta=None):
        self.assertEqual(len(actual), len(expected))
        for a, e in zip(actual, expected):
            self.assertAlmostEqual(a, e, places=places, delta=delta)

    def test_shards_do_not_change_fit(self):
        path = self.make()
        base = self.fit(path, shards=1)
        for shards in (2, 16, 128, 4000, 10 ** 12):
            other = self.fit(path, shards=shards)
            self.assertEqual(base["coef"], other["coef"])
            self.assertEqual(base["intercept"], other["intercept"])
            self.assertEqual(base["r2"], other["r2"])
            self.assertEqual(base["rmse"], other["rmse"])
            self.assertEqual(base["residual_mean"], other["residual_mean"])

    def test_weight_unit_does_not_change_fit(self):
        base = self.fit(self.make(weight_scale=1.0))
        for scale in (1000.0, 0.001):
            other = self.fit(self.make("w.bin", weight_scale=scale))
            self.assertCloseList(base["coef"], other["coef"], places=9)
            self.assertAlmostEqual(base["intercept"], other["intercept"], places=9)
            self.assertAlmostEqual(base["r2"], other["r2"], places=12)
            self.assertAlmostEqual(base["rmse"], other["rmse"], places=9)
            self.assertAlmostEqual(base["residual_mean"], other["residual_mean"], places=9)

    def test_common_offset_only_moves_intercept(self):
        base = self.fit(self.make())
        moved = self.fit(self.make("o.bin", offset_x=1e8, offset_y=1e8))
        self.assertCloseList(base["coef"], moved["coef"], delta=1e-6)
        shift = 1e8 - sum(c * 1e8 for c in base["coef"])
        self.assertAlmostEqual(base["intercept"] + shift, moved["intercept"], delta=0.5)
        self.assertAlmostEqual(base["r2"], moved["r2"], places=9)
        self.assertAlmostEqual(base["rmse"], moved["rmse"], delta=1e-6)
        self.assertAlmostEqual(base["residual_mean"], moved["residual_mean"], delta=1e-6)

    def test_feature_scale_reciprocally_scales_slopes(self):
        base = self.fit(self.make())
        shrunk = self.fit(self.make("x.bin", scale_x=1e-4))
        self.assertCloseList([c * 1e4 for c in base["coef"]], shrunk["coef"], delta=1e-4)
        self.assertAlmostEqual(base["intercept"], shrunk["intercept"], places=9)
        self.assertAlmostEqual(base["rmse"], shrunk["rmse"], places=9)
        self.assertAlmostEqual(base["r2"], shrunk["r2"], places=12)

    def test_target_scale_scales_model_and_errors(self):
        base = self.fit(self.make())
        scaled = self.fit(self.make("y.bin", scale_y=1000.0))
        self.assertCloseList([c * 1000.0 for c in base["coef"]], scaled["coef"], delta=1e-6)
        self.assertAlmostEqual(base["intercept"] * 1000.0, scaled["intercept"], delta=1e-6)
        self.assertAlmostEqual(base["rmse"] * 1000.0, scaled["rmse"], delta=1e-6)
        self.assertAlmostEqual(base["r2"], scaled["r2"], places=12)

    def test_huber_recovers_truth_with_outliers(self):
        path = self.make(rows=20000, cols=10, outliers=0.05)
        fit = self.fit(path, delta=0.35, max_iter=50)
        self.assertTrue(fit["converged"])
        self.assertCloseList(fit["coef"], truth(10), delta=0.02)
        self.assertAlmostEqual(fit["intercept"], 2.5, delta=0.02)

    def test_huber_scales_with_target_and_delta(self):
        base = self.fit(self.make(rows=8000, outliers=0.05), delta=0.35)
        scaled = self.fit(self.make("h.bin", rows=8000, outliers=0.05, scale_y=1000.0),
                          delta=350.0)
        self.assertTrue(scaled["converged"])
        self.assertCloseList([c * 1000.0 for c in base["coef"]], scaled["coef"], delta=1e-6)
        self.assertAlmostEqual(base["intercept"] * 1000.0, scaled["intercept"], delta=1e-6)

    def test_huber_ignores_weight_units_and_offsets(self):
        base = self.fit(self.make(rows=8000, outliers=0.05), delta=0.35)
        moved = self.fit(self.make("m.bin", rows=8000, outliers=0.05,
                                   weight_scale=1000.0, offset_x=1e8, offset_y=1e8),
                         delta=0.35)
        self.assertCloseList(base["coef"], moved["coef"], delta=1e-6)
        shift = 1e8 - sum(c * 1e8 for c in base["coef"])
        self.assertAlmostEqual(base["intercept"] + shift, moved["intercept"], delta=0.5)

    def test_wide_feature_tables(self):
        for cols in (28, 40):
            fit = self.fit(self.make("wide%s.bin" % cols, rows=3000, cols=cols))
            self.assertEqual(fit["cols"], cols)
            self.assertCloseList(fit["coef"], truth(cols), delta=0.05)


if __name__ == "__main__":
    unittest.main()
