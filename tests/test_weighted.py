import math
import unittest

from evtstat import audit


class WeightedTailTests(unittest.TestCase):
    def test_tie_shares_tail_weight(self):
        # W = 12, f = 0.5 -> target 6. Descending: 10(w2), then tie at 6(w8).
        out = audit([10, 2, 6, 8, 4, 2], tail_fraction=0.5, return_period=50)
        self.assertEqual(out["threshold"], 6.0)
        self.assertAlmostEqual(out["mean_excess"], (2.0 / 6.0) * 4.0)
        self.assertAlmostEqual(out["hill"], (2.0 / 6.0) * math.log(10.0 / 6.0))
        self.assertIsNone(out["pickands"])  # quantiles collapse on ties

    def test_exact_cumulative_target(self):
        # W = 12, f = 0.5 -> target 6 hit exactly after values 10, 8.
        out = audit([4, 3, 6, 1, 8, 4, 2, 2, 10, 2], tail_fraction=0.5)
        self.assertEqual(out["threshold"], 8.0)
        self.assertAlmostEqual(out["mean_excess"], (2.0 / 6.0) * 2.0)

    def test_zero_weight_observations_are_ignored(self):
        base = [1, 1, 2, 1, 3, 1, 4, 1]
        with_huge_zero = [1e12, 0] + base
        a, b = audit(base, tail_fraction=0.5), audit(with_huge_zero, tail_fraction=0.5)
        self.assertEqual((b["n"], b["positive"]), (5, 4))
        for key in ("threshold", "mean_excess", "hill", "moment",
                    "pickands", "return_level"):
            self.assertEqual(a[key], b[key], key)

    def test_constant_sample_is_degenerate(self):
        out = audit([7, 1, 7, 2, 7, 3, 7, 4], tail_fraction=0.25)
        self.assertEqual(out["threshold"], 7.0)
        self.assertEqual((out["mean_excess"], out["excess_ratio"], out["hill"]),
                         (0.0, 0.0, 0.0))
        self.assertIsNone(out["moment"])
        self.assertIsNone(out["pickands"])
        self.assertEqual(out["return_level"], 7.0)

    def test_weight_scaling_invariance(self):
        rows = [1, 1, 2, 2, 3, 1, 4, 3, 5, 1]
        base = audit(rows, tail_fraction=0.4)
        for factor in (1e-9, 0.37, 1234.0, 1e7):
            scaled = [v for i, v in enumerate(rows) if i % 2 == 0]
            scaled = [z for pair in zip(scaled, [rows[2 * j + 1] * factor
                                                 for j in range(5)]) for z in pair]
            other = audit(scaled, tail_fraction=0.4)
            for key in ("threshold", "mean_excess", "excess_ratio", "hill",
                        "moment", "pickands", "return_level"):
                self.assertTrue(
                    math.isclose(base[key], other[key], rel_tol=1e-12, abs_tol=1e-12)
                    if base[key] is not None else other[key] is None, key)

    def test_observation_scaling_proportionality(self):
        rows = [1, 1, 2, 2, 3, 1, 4, 3, 5, 1]
        for scale in (0.01, 9.0, 1e5):
            scaled = [v * scale if i % 2 == 0 else v for i, v in enumerate(rows)]
            a = audit(rows, tail_fraction=0.4, return_period=80)
            b = audit(scaled, tail_fraction=0.4, return_period=80)
            for key in ("threshold", "mean_excess", "return_level"):
                self.assertAlmostEqual(a[key] * scale, b[key], delta=abs(a[key]) * scale * 1e-11)
            for key in ("excess_ratio", "hill", "moment", "pickands"):
                if a[key] is None:
                    self.assertIsNone(b[key])
                else:
                    self.assertAlmostEqual(a[key], b[key], places=10)

    def test_order_and_shard_invariance(self):
        import random
        rows = [1, 1, 8, 2, 2, 3, 5, 0, 4, 2, 9, 1, 3, 4, 7, 2]
        reference = audit(rows, tail_fraction=0.3, return_period=25)
        pairs = [(rows[2 * i], rows[2 * i + 1]) for i in range(8)]
        rng = random.Random(7)
        rng.shuffle(pairs)
        shuffled = [v for pair in pairs for v in pair]
        for shard in (1, 2, 3, 5, 4096):
            got = audit(rows, tail_fraction=0.3, return_period=25, shard_rows=shard)
            other = audit(shuffled, tail_fraction=0.3, return_period=25,
                          shard_rows=shard)
            for result in (got, other):
                self.assertEqual(result["n"], 8)
                self.assertEqual(result["positive"], 7)
                for key, value in reference.items():
                    if value is None:
                        self.assertIsNone(result[key])
                    else:
                        self.assertAlmostEqual(result[key], value, places=11)

    def test_rejects_invalid_observations(self):
        for bad in ([float("nan"), 1, 2, 1], [float("inf"), 1, 2, 1],
                    [-1, 1, 2, 1], [0, 1, 2, 1], [1, float("nan"), 2, 1],
                    [1, -0.5, 2, 1], [1, 0, 2, 0]):
            with self.assertRaises(ValueError):
                audit(bad)

    def test_rejects_invalid_parameters(self):
        rows = [1, 1, 2, 1]
        for kwargs in (dict(tail_fraction=0), dict(tail_fraction=1),
                       dict(tail_fraction=float("nan")),
                       dict(return_period=1), dict(return_period=0.5),
                       dict(shard_rows=0), dict(shard_rows=-1)):
            with self.assertRaises(ValueError):
                audit(rows, **kwargs)
        for kwargs in (dict(tail_fraction=True), dict(return_period=True),
                       dict(shard_rows=1.0), dict(shard_rows=False)):
            with self.assertRaises(ValueError):
                audit(rows, **kwargs)


if __name__ == "__main__":
    unittest.main()
