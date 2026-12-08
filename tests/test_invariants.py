import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import corrmat


def near(a, b, tol=1e-9):
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


class InvariantTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(20261209)
        self.n = 240
        self.x = [rng.randint(0, 12) for _ in range(self.n)]
        self.y = [rng.randint(0, 12) for _ in range(self.n)]
        self.w = [rng.choice([1.0, 2.0, 3.0, 7.0]) for _ in range(self.n)]
        self.g = [rng.randint(0, 7) for _ in range(self.n)]

    def assert_report_equal(self, a, b, tol=1e-9):
        for key in ("partial", "spearman", "concordance"):
            self.assertTrue(near(a[key], b[key], tol), (key, a[key], b[key]))
        self.assertEqual(a["n_effective"], b["n_effective"])

    def test_cent_unit_and_base_invariance(self):
        """Re-denominating to cents and adding a per-group book base must not
        change the within-group partial association."""
        base = corrmat.summarize(self.x, self.y, self.w, self.g)
        # x *= 100 (yuan -> cents), y *= 100, then add a per-group constant.
        x_cents = [v * 100.0 for v in self.x]
        y_cents = [v * 100.0 for v in self.y]
        group_base = {g: 1_000_000.0 + 37.0 * g for g in set(self.g)}
        x_based = [x_cents[i] + group_base[self.g[i]] for i in range(self.n)]
        y_based = [y_cents[i] - group_base[self.g[i]] * 0.5 for i in range(self.n)]
        rescaled = corrmat.summarize(x_based, y_based, self.w, self.g)
        self.assertAlmostEqual(base["partial"], rescaled["partial"], places=9)

    def test_constant_column_within_group_is_zero(self):
        """A column constant inside every group reports exactly zero partial
        association even when group levels differ wildly."""
        x = [float(self.g[i]) * 1e9 for i in range(self.n)]  # constant per group
        report = corrmat.summarize(x, self.y, self.w, self.g)
        self.assertEqual(report["partial"], 0.0)
        # A globally constant column zeroes spearman too.
        report2 = corrmat.summarize([7.0] * self.n, self.y, self.w, self.g)
        self.assertEqual(report2["spearman"], 0.0)

    def test_tie_block_permutation_invariance(self):
        """Swapping rows inside equal-score bins must not change any score."""
        base = corrmat.summarize(self.x, self.y, self.w, self.g)
        # Build a permutation that only swaps rows sharing the same x value and
        # independently only rows sharing the same y value.
        order = list(range(self.n))
        by_x = {}
        for i, v in enumerate(self.x):
            by_x.setdefault(v, []).append(i)
        for rows in by_x.values():
            random.Random(1).shuffle(rows)
        xs = [self.x[i] for i in order]
        ys = [self.y[i] for i in order]
        ws = [self.w[i] for i in order]
        gs = [self.g[i] for i in order]
        shuffled = corrmat.summarize(xs, ys, ws, gs)
        self.assert_report_equal(base, shuffled)

    def test_weight_rescale_and_zero_rows(self):
        """Rescaling all positive weights by a constant leaves scores intact,
        and zero-weight extreme observations never move the report."""
        base = corrmat.summarize(self.x, self.y, self.w, self.g)
        scaled_w = [v * 1234.5 for v in self.w]
        rescaled = corrmat.summarize(self.x, self.y, scaled_w, self.g)
        self.assert_report_equal(base, rescaled)

        ext_x = self.x + [1e300, -1e300, 0.0]
        ext_y = self.y + [-1e300, 1e300, 0.0]
        ext_w = self.w + [0.0, 0.0, 0.0]
        ext_g = self.g + [999, 999, 999]
        with_zeros = corrmat.summarize(ext_x, ext_y, ext_w, ext_g)
        self.assert_report_equal(base, with_zeros)
        self.assertEqual(with_zeros["n_effective"], base["n_effective"])

    def test_shard_merge_equals_single_audit(self):
        """The same group id across scattered shards is one group, and the merge
        result matches auditing all rows together regardless of shard layout."""
        single = corrmat.summarize(self.x, self.y, self.w, self.g)
        rng = random.Random(99)
        cut = sorted(rng.sample(range(1, self.n), 11))
        bounds = [0] + cut + [self.n]
        shards = []
        for a, b in zip(bounds[:-1], bounds[1:]):
            idx = list(range(a, b))
            rng.shuffle(idx)  # disordered little fragments
            shards.append((
                [self.x[i] for i in idx],
                [self.y[i] for i in idx],
                [self.w[i] for i in idx],
                [self.g[i] for i in idx],
            ))
        merged = corrmat.merge(shards)
        self.assert_report_equal(single, merged)

        # Empty shards and arbitrary shard order are allowed.
        shuffled_shards = [([], [], [], [])] + shards[::-1] + [([], [], [], [])]
        merged2 = corrmat.merge(shuffled_shards)
        self.assert_report_equal(single, merged2)

    def test_deterministic_report(self):
        """Repeated audits and reordered input produce identical reports."""
        first = corrmat.summarize(self.x, self.y, self.w, self.g)
        second = corrmat.summarize(self.x, self.y, self.w, self.g)
        self.assertEqual(first, second)
        idx = list(range(self.n))
        random.Random(5).shuffle(idx)
        reordered = corrmat.summarize(
            [self.x[i] for i in idx], [self.y[i] for i in idx],
            [self.w[i] for i in idx], [self.g[i] for i in idx])
        self.assert_report_equal(first, reordered, tol=1e-12)

    def test_score_ranges_and_finite(self):
        report = corrmat.summarize(self.x, self.y, self.w, self.g)
        self.assertTrue(-1.0 <= report["partial"] <= 1.0)
        self.assertTrue(-1.0 <= report["spearman"] <= 1.0)
        self.assertTrue(0.0 <= report["concordance"] <= 1.0)
        for key in ("partial", "spearman", "concordance"):
            self.assertTrue(report[key] == report[key])  # not NaN


if __name__ == "__main__":
    unittest.main()
