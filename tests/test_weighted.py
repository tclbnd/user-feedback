import math
import os
import random
import tempfile
import unittest
from array import array
from pathlib import Path

from evtstat import audit, audit_file, generate, HEADER, MAGIC


def close(a, b, rel=1e-10, abs_tol=1e-12):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=rel, abs_tol=abs_tol)


class WeightedThresholdTests(unittest.TestCase):
    def test_tied_threshold_shares_tail_weight(self):
        # W=6, f=1/2 -> target 3.  x=100 (w=1) is above; the x=10 tie group
        # has total weight 4; u=10 and the two tied rows share theta=1/2.
        out = audit([100, 1, 10, 2, 10, 2, 5, 1], tail_fraction=0.5)
        self.assertEqual((out["n"], out["positive"], out["threshold"]), (4, 4, 10.0))
        self.assertAlmostEqual(out["mean_excess"], 30.0, places=12)
        self.assertAlmostEqual(out["excess_ratio"], 3.0, places=12)
        self.assertAlmostEqual(out["hill"], math.log(10) / 3.0, places=12)
        # M1 = L/3, M2 = L^2/3 -> M1^2/M2 = 1/3 -> moment = L/3 + 1/4 > 1
        self.assertAlmostEqual(out["moment"], math.log(10) / 3.0 + 0.25, places=12)
        self.assertIsNone(out["pickands"])  # U(f/4) == U(f/2) == u
        self.assertIsNone(out["return_level"])  # xi >= 1

    def test_weighted_quantile_uses_weights_not_row_count(self):
        # Three positive rows; the heavy x=10 group (w=100) owns the target.
        out = audit([100, 1, 10, 100, 5, 1, 999, 0.0], tail_fraction=0.5)
        self.assertEqual((out["n"], out["positive"]), (4, 3))
        self.assertEqual(out["threshold"], 10.0)
        # Only x=100 is strictly above u; D = f*W = 0.5*102 = 51.
        self.assertAlmostEqual(out["mean_excess"], (1.0 / 51.0) * 90.0, places=12)
        self.assertAlmostEqual(out["hill"], math.log(10) / 51.0, places=12)

    def test_pickands_three_distinct_thresholds(self):
        rows = [16, 1, 8, 1, 4, 1, 2, 1]
        out = audit(rows, tail_fraction=0.9, return_period=20.0)
        self.assertEqual(out["threshold"], 2.0)
        self.assertAlmostEqual(
            out["pickands"], math.log((16 - 8) / (8 - 2)) / math.log(2.0), places=12)
        # Analytic moment for this tail: c=5/18 per above group, M1=(5/3)L,
        # M2=(35/9)L^2, M1^2/M2=5/7 -> xi = (5/3)ln2 - 3/4.
        xi = (5.0 / 3.0) * math.log(2.0) - 0.75
        self.assertAlmostEqual(out["moment"], xi, places=12)
        e = 55.0 / 9.0
        sigma = e * (1.0 - xi)
        expected_level = 2.0 + sigma * (20.0 ** xi - 1.0) / xi
        self.assertTrue(close(out["return_level"], expected_level, rel=1e-10),
                        (out["return_level"], expected_level))

    def test_constant_sample_is_degenerate(self):
        for flat in ([7, 1, 7, 1, 7, 1, 7, 1],
                     [3.0, 2.5, 3.0, 0.0, 3.0, 4.0, 3.0, 0.0]):
            out = audit(flat, tail_fraction=0.37, return_period=50.0)
            self.assertEqual(out["threshold"], 3.0 if 3.0 in flat else 7.0)
            self.assertEqual(out["mean_excess"], 0.0)
            self.assertEqual(out["excess_ratio"], 0.0)
            self.assertEqual(out["hill"], 0.0)
            self.assertIsNone(out["moment"])
            self.assertIsNone(out["pickands"])
            self.assertEqual(out["return_level"], out["threshold"])

    def test_zero_weight_extreme_rows_are_ignored(self):
        base = [2, 1, 4, 1, 8, 1, 16, 1]
        enriched = base + [1e300, 0.0, 1e308, 0.0, 1.0, 0.0]
        a = audit(base, tail_fraction=0.5)
        b = audit(enriched, tail_fraction=0.5)
        self.assertEqual((b["n"], b["positive"]), (7, 4))
        for key in ("threshold", "mean_excess", "excess_ratio", "hill",
                    "moment", "pickands", "return_level"):
            self.assertTrue(close(a[key], b[key]), (key, a[key], b[key]))

    def test_array_input_matches_list(self):
        rows = [2, 1, 4, 1, 8, 1, 16, 1]
        a = audit(rows, tail_fraction=0.5)
        b = audit(array("d", rows), tail_fraction=0.5)
        for key in ("threshold", "mean_excess", "hill", "moment"):
            self.assertTrue(close(a[key], b[key]), key)


class InvarianceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = random.Random(4242)
        pool = [0.5, 1.0, 2.0, 3, 4, 5, 7.5, 10, 12.5, 20, 50, 100]
        cls.rows = []
        for i in range(240):
            x = float(rng.choice(pool)) if rng.random() < 0.6 else rng.uniform(1, 200)
            w = 0.0 if i % 13 == 0 else (2 + i % 9) / 8.0
            cls.rows.extend([x, w])
        cls.base = audit(cls.rows, tail_fraction=0.05, return_period=100.0)

    def test_permutation_invariant(self):
        pairs = [(self.rows[2 * i], self.rows[2 * i + 1])
                 for i in range(len(self.rows) // 2)]
        for seed in range(5):
            rng = random.Random(seed)
            shuffled = pairs[:]
            rng.shuffle(shuffled)
            flat = [v for pair in shuffled for v in pair]
            got = audit(flat, tail_fraction=0.05, return_period=100.0)
            for key in ("threshold", "mean_excess", "excess_ratio", "hill",
                        "moment", "pickands", "return_level"):
                self.assertTrue(close(self.base[key], got[key], rel=1e-12),
                                (seed, key, self.base[key], got[key]))

    def test_shard_rows_invariant(self):
        for shard in (1, 2, 3, 7, 4096, 100000):
            got = audit(self.rows, tail_fraction=0.05,
                        return_period=100.0, shard_rows=shard)
            for key in ("threshold", "mean_excess", "hill", "moment", "pickands"):
                self.assertTrue(close(self.base[key], got[key], rel=1e-14),
                                (shard, key))

    def test_uniform_weight_scale_invariant(self):
        for lam in (0.5, 2.0, 1000.0, 1e-6, 1e6, 7.3):
            scaled = []
            for i in range(len(self.rows) // 2):
                scaled.extend([self.rows[2 * i], self.rows[2 * i + 1] * lam])
            got = audit(scaled, tail_fraction=0.05, return_period=100.0)
            for key in ("threshold", "mean_excess", "excess_ratio", "hill",
                        "moment", "pickands", "return_level"):
                self.assertTrue(close(self.base[key], got[key], rel=1e-12),
                                (lam, key, self.base[key], got[key]))

    def test_observation_scale_proportional(self):
        for c in (1000.0, 0.001, 1e6, 1e-6, 2.5):
            scaled = []
            for i in range(len(self.rows) // 2):
                scaled.extend([self.rows[2 * i] * c, self.rows[2 * i + 1]])
            got = audit(scaled, tail_fraction=0.05, return_period=100.0)
            self.assertTrue(close(got["threshold"], self.base["threshold"] * c, rel=1e-12))
            self.assertTrue(close(got["mean_excess"], self.base["mean_excess"] * c, rel=1e-10))
            if self.base["return_level"] is not None and got["return_level"] is not None:
                self.assertTrue(close(got["return_level"],
                                      self.base["return_level"] * c, rel=1e-9))
            for key in ("excess_ratio", "hill", "moment", "pickands"):
                self.assertTrue(close(self.base[key], got[key], rel=1e-9, abs_tol=1e-10),
                                (c, key))


class ValidationTests(unittest.TestCase):
    def test_invalid_rows(self):
        bad = [
            [], [1.0], [1.0, 1.0, 2.0],
            [float("nan"), 1, 2, 1], [float("inf"), 1, 2, 1],
            [0.0, 1, 2, 1], [-3.0, 1, 2, 1],
            [2.0, -0.1, 3, 1], [2.0, 0.0, 3, 0.0],
        ]
        for flat in bad:
            with self.assertRaises(ValueError):
                audit(flat)

    def test_invalid_parameters(self):
        with self.assertRaises(ValueError):
            audit([2, 1], tail_fraction=0.0)
        with self.assertRaises(ValueError):
            audit([2, 1], tail_fraction=1.0)
        with self.assertRaises(ValueError):
            audit([2, 1], tail_fraction=-0.2)
        with self.assertRaises(ValueError):
            audit([2, 1], tail_fraction=float("nan"))
        with self.assertRaises(ValueError):
            audit([2, 1], tail_fraction=float("inf"))
        with self.assertRaises(ValueError):
            audit([2, 1], return_period=1.0)
        with self.assertRaises(ValueError):
            audit([2, 1], return_period=0.5)
        with self.assertRaises(ValueError):
            audit([2, 1], return_period=float("nan"))
        with self.assertRaises(ValueError):
            audit([2, 1], shard_rows=0)
        with self.assertRaises(ValueError):
            audit([2, 1], shard_rows=-3)
        with self.assertRaises(ValueError):
            audit([2, 1], shard_rows=1.5)
        with self.assertRaises(ValueError):
            audit([2, 1], shard_rows="x")

    def test_boolean_parameters_rejected(self):
        for kwargs in (dict(tail_fraction=True), dict(tail_fraction=False),
                       dict(return_period=True), dict(return_period=False),
                       dict(shard_rows=True), dict(shard_rows=False)):
            with self.assertRaises(ValueError):
                audit([2, 1, 4, 1], **kwargs)

    def test_file_corruption_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "peaks.bin"
            generate(path, 64, 114)
            good = path.read_bytes()
            audit_file(path)  # must work
            for label, blob in (
                ("truncated", good[:-16]),
                ("trailing", good + b"\0" * 16),
                ("short", good[:10]),
                ("magic", b"XXXXXX\0\0" + good[8:]),
            ):
                bad = Path(temp) / ("bad-%s.bin" % label)
                bad.write_bytes(blob)
                with self.assertRaises(ValueError):
                    audit_file(bad)


if __name__ == "__main__":
    unittest.main()
