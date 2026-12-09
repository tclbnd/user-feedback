import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reference import reference

from tailstat import audit

STAT_FIELDS = (
    "q_low", "median", "q_high", "trimmed_mean", "winsor_std",
    "lower_cvar", "upper_cvar", "winsor_skew", "winsor_excess",
)
SHAPE_FIELDS = ("winsor_skew", "winsor_excess")


def flatten(pairs):
    flat = []
    for x, w in pairs:
        flat.extend((x, w))
    return flat


def assert_stats_equal(testcase, got, expected, rel=1e-12, abs_tol=1e-9):
    for field in STAT_FIELDS:
        g, e = got[field], expected[field]
        if e is None:
            testcase.assertIsNone(g, field)
        else:
            testcase.assertIsNotNone(g, field)
            testcase.assertTrue(
                math.isclose(g, e, rel_tol=rel, abs_tol=abs_tol),
                "%s: got %r expected %r" % (field, g, e),
            )


class ReferenceCrossCheck(unittest.TestCase):
    def test_matches_python_reference_on_mixed_tiers(self):
        pairs = [
            (0.5, 1.0), (1.5, 2.0), (1.5, 0.5), (4.0, 3.0),
            (7.25, 1.25), (9.0, 2.75), (11.0, 0.5), (11.0, 1.0),
            (-3.0, 0.0), (100.0, 0.0),
        ]
        for alpha in (0.05, 0.1, 0.25, 0.4):
            flat = flatten(pairs)
            got = audit(flat, alpha=alpha)
            expected = reference(flat, alpha=alpha)
            assert_stats_equal(self, got, expected)

    def test_matches_reference_with_intra_tier_trim_edges(self):
        # alpha * W lands strictly inside a tier on both tails.
        pairs = [(1.0, 1.0), (2.0, 6.0), (3.0, 1.0), (4.0, 2.0)]
        flat = flatten(pairs)
        for alpha in (0.08, 0.17, 0.33):
            assert_stats_equal(self, audit(flat, alpha=alpha),
                               reference(flat, alpha=alpha))

    def test_matches_reference_on_random_weighted_samples(self):
        rng = random.Random(20261209)
        for _ in range(25):
            m = rng.randint(4, 40)
            pairs = []
            for _ in range(m):
                x = rng.uniform(-50, 50)
                if rng.random() < 0.25:
                    x = float(rng.randint(-3, 3))  # induce duplicate values
                w = 0.0 if rng.random() < 0.1 else rng.uniform(0.05, 5.0)
                pairs.append((x, w))
            if not any(w > 0 for _, w in pairs):
                pairs[0] = (rng.uniform(-1, 1), 1.0)
            flat = flatten(pairs)
            alpha = rng.uniform(0.02, 0.45)
            assert_stats_equal(self, audit(flat, alpha=alpha),
                               reference(flat, alpha=alpha), rel=1e-10)


class TransformationInvariants(unittest.TestCase):
    def setUp(self):
        rng = random.Random(77)
        self.pairs = []
        for i in range(120):
            x = rng.gauss(10.0, 3.0)
            if i % 11 == 0:
                x = float(rng.randint(8, 12))
            w = 0.0 if i % 29 == 0 else rng.uniform(0.2, 4.0)
            self.pairs.append((x, w))
        self.pairs[0] = (self.pairs[0][0], 1.0)

    def test_common_translation_only_moves_locations(self):
        base = audit(flatten(self.pairs), alpha=0.15)
        shift = 1_000_000_007.0
        moved = audit(flatten([(x + shift, w) for x, w in self.pairs]), alpha=0.15)
        for field in ("q_low", "median", "q_high", "trimmed_mean",
                      "lower_cvar", "upper_cvar"):
            self.assertAlmostEqual(moved[field] - base[field], shift, places=6)
        for field in ("winsor_std", "winsor_skew", "winsor_excess"):
            # README permits double-precision rounding; near-zero shape values
            # need an absolute tolerance rather than a relative one.
            self.assertTrue(math.isclose(moved[field], base[field],
                                         rel_tol=1e-9, abs_tol=1e-7), field)

    def test_positive_scale_multiplies_location_and_scale(self):
        base = audit(flatten(self.pairs), alpha=0.2)
        scale = 1234.5
        scaled = audit(flatten([(x * scale, w) for x, w in self.pairs]), alpha=0.2)
        for field in ("q_low", "median", "q_high", "trimmed_mean",
                      "lower_cvar", "upper_cvar"):
            self.assertTrue(math.isclose(scaled[field], base[field] * scale,
                                         rel_tol=1e-10), field)
        self.assertAlmostEqual(scaled["winsor_std"], base["winsor_std"] * scale,
                               delta=abs(base["winsor_std"]) * 1e-10)
        self.assertTrue(math.isclose(scaled["winsor_skew"], base["winsor_skew"],
                                     rel_tol=1e-9, abs_tol=1e-9))
        self.assertTrue(math.isclose(scaled["winsor_excess"], base["winsor_excess"],
                                     rel_tol=1e-9, abs_tol=1e-9))

    def test_negative_scale_swaps_tails_and_flips_skew(self):
        base = audit(flatten(self.pairs), alpha=0.18)
        flipped = audit(flatten([(-x, w) for x, w in self.pairs]), alpha=0.18)
        self.assertAlmostEqual(flipped["q_low"], -base["q_high"], places=10)
        self.assertAlmostEqual(flipped["q_high"], -base["q_low"], places=10)
        self.assertAlmostEqual(flipped["median"], -base["median"], places=10)
        self.assertAlmostEqual(flipped["trimmed_mean"], -base["trimmed_mean"], places=9)
        self.assertAlmostEqual(flipped["lower_cvar"], -base["upper_cvar"], places=9)
        self.assertAlmostEqual(flipped["upper_cvar"], -base["lower_cvar"], places=9)
        self.assertAlmostEqual(flipped["winsor_std"], base["winsor_std"], places=9)
        self.assertAlmostEqual(flipped["winsor_skew"], -base["winsor_skew"], places=8)
        self.assertAlmostEqual(flipped["winsor_excess"], base["winsor_excess"], places=8)

    def test_weight_rescaling_leaves_stats_unchanged(self):
        base = audit(flatten(self.pairs), alpha=0.1)
        for factor in (0.0007, 31337.0):
            rescaled = audit(flatten([(x, w * factor) for x, w in self.pairs]),
                             alpha=0.1)
            assert_stats_equal(self, rescaled, base, rel=1e-11)


class ExtremeUnitsAndRanges(unittest.TestCase):
    def test_huge_and_tiny_weight_units_agree(self):
        rng = random.Random(31337)
        pairs = [(rng.uniform(-5, 5), rng.uniform(0.5, 2.0)) for _ in range(60)]
        flat = flatten(pairs)
        base = audit(flat, alpha=0.2)
        huge = audit(flatten([(x, w * 1e300) for x, w in pairs]), alpha=0.2)
        tiny = audit(flatten([(x, w * 1e-300) for x, w in pairs]), alpha=0.2)
        assert_stats_equal(self, huge, base, rel=1e-10)
        assert_stats_equal(self, tiny, base, rel=1e-10, abs_tol=1e-12)

    def test_extreme_value_scales_keep_location_and_scale_consistent(self):
        pairs = [(float(i), 1.0 + (i % 4)) for i in range(-8, 9)]
        flat = flatten(pairs)
        base = audit(flat, alpha=0.15)
        for scale in (1e200, 1e-200, -1e150):
            scaled = audit(flatten([(x * scale, w) for x, w in pairs]),
                           alpha=0.15)
            sign = -1.0 if scale < 0 else 1.0
            magnitude = abs(scale)
            for field in ("median", "trimmed_mean"):
                self.assertTrue(math.isclose(
                    scaled[field], sign * base[field] * magnitude,
                    rel_tol=1e-9, abs_tol=1e-12), field)
            self.assertTrue(math.isclose(scaled["winsor_std"],
                                         base["winsor_std"] * magnitude,
                                         rel_tol=1e-9))
            if sign < 0:
                self.assertTrue(math.isclose(scaled["q_low"],
                                             -base["q_high"] * magnitude,
                                             rel_tol=1e-9, abs_tol=1e-12))
                self.assertTrue(math.isclose(scaled["upper_cvar"],
                                             -base["lower_cvar"] * magnitude,
                                             rel_tol=1e-9, abs_tol=1e-12))

    def test_negative_scale_mirror_is_exact_for_symmetric_tiers(self):
        pairs = [(-3.0, 1.0), (-1.0, 2.0), (1.0, 2.0), (3.0, 1.0)]
        flat = flatten(pairs)
        base = audit(flat, alpha=0.2)
        mirror = audit(flatten([(-x, w) for x, w in pairs]), alpha=0.2)
        self.assertAlmostEqual(mirror["q_low"], -base["q_high"], places=12)
        self.assertAlmostEqual(mirror["q_high"], -base["q_low"], places=12)
        self.assertAlmostEqual(mirror["median"], 0.0, places=12)
        self.assertAlmostEqual(mirror["lower_cvar"], -base["upper_cvar"], places=12)
        self.assertAlmostEqual(mirror["upper_cvar"], -base["lower_cvar"], places=12)
        self.assertAlmostEqual(mirror["winsor_skew"], -base["winsor_skew"], places=10)


class OrderingAndBatchingInvariants(unittest.TestCase):
    def test_reordering_and_split_weights_are_identical(self):
        rng = random.Random(9001)
        pairs = [(rng.uniform(-10, 10), rng.uniform(0.1, 3.0)) for _ in range(80)]
        # force a wide duplicate tier
        pairs += [(2.5, 1.0)] * 12
        flat = flatten(pairs)
        base = audit(flat, alpha=0.21)

        shuffled = pairs[:]
        rng.shuffle(shuffled)
        reordered = audit(flatten(shuffled), alpha=0.21)
        assert_stats_equal(self, reordered, base)

        split = []
        for x, w in pairs:
            split.append((x, w / 3.0))
            split.append((x, w - w / 3.0))
        split_audit = audit(flatten(split), alpha=0.21)
        assert_stats_equal(self, split_audit, base)

    def test_shard_rows_does_not_change_conclusions(self):
        rng = random.Random(555)
        flat = flatten([(rng.uniform(0, 100), rng.uniform(0.1, 2.0))
                        for _ in range(300)])
        base = audit(flat, alpha=0.12, shard_rows=1)
        for shard in (2, 7, 4096, 1_000_000):
            assert_stats_equal(self, audit(flat, alpha=0.12, shard_rows=shard),
                               base)

    def test_zero_weight_rows_never_bias_results(self):
        clean = flatten([(1.0, 1.0), (2.0, 2.0), (3.0, 1.0)])
        polluted = flatten([
            (1.0, 1.0), (2.0, 2.0), (3.0, 1.0),
            (10_000.0, 0.0), (-9_999.0, 0.0), (float("nan"), 0.0),
        ])
        # NaN with zero weight is still an invalid value per the finiteness rule
        with self.assertRaises(ValueError):
            audit(polluted, alpha=0.2)
        finite_pollution = flatten([
            (1.0, 1.0), (2.0, 2.0), (3.0, 1.0),
            (10_000.0, 0.0), (-9_999.0, 0.0),
        ])
        got = audit(finite_pollution, alpha=0.2)
        self.assertEqual((got["n"], got["positive"]), (5, 3))
        assert_stats_equal(self, got, audit(clean, alpha=0.2))


if __name__ == "__main__":
    unittest.main()
