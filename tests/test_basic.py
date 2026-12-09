import array
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import histstat  # noqa: E402


def reference_analyze(a, b, w, n_bins=32):
    """Small independent double-precision oracle for ordinary-weight fixtures."""
    n = len(a)
    pa = [0.0] * n_bins
    pb = [0.0] * n_bins
    pab = {}
    total = 0.0
    square_total = 0.0
    n_pos = 0

    for ai, bi, wi in zip(a, b, w):
        wi = float(wi)
        if wi == 0.0:
            continue
        n_pos += 1
        pa[ai] += wi
        pb[bi] += wi
        key = (ai, bi)
        pab[key] = pab.get(key, 0.0) + wi
        total += wi
        square_total += wi * wi

    h_a = -sum((v / total) * math.log(v / total) for v in pa if v > 0.0)
    h_b = -sum((v / total) * math.log(v / total) for v in pb if v > 0.0)
    h_ab = -sum((v / total) * math.log(v / total) for v in pab.values() if v > 0.0)
    mi = h_a + h_b - h_ab
    nmi = 0.0 if h_a + h_b == 0.0 else (2.0 * mi) / (h_a + h_b)

    jsd = 0.0
    for k in range(n_bins):
        p = pa[k] / total
        q = pb[k] / total
        m = 0.5 * (p + q)
        if m > 0.0:
            if p > 0.0:
                jsd += 0.5 * p * math.log(p / m)
            if q > 0.0:
                jsd += 0.5 * q * math.log(q / m)

    gini_a = 1.0 - sum((v / total) ** 2 for v in pa)
    n_eff = (total * total) / square_total
    return {
        "h_a": h_a,
        "h_b": h_b,
        "h_ab": h_ab,
        "mi": max(0.0, mi),
        "nmi": min(1.0, max(0.0, nmi)),
        "jsd": min(math.log(2.0), max(0.0, jsd)),
        "gini_a": gini_a,
        "n_eff": n_eff,
        "n_pos": n_pos,
    }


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


class TestNumericalContract(unittest.TestCase):
    SCALE_KEYS = (
        "h_a",
        "h_b",
        "h_ab",
        "mi",
        "nmi",
        "jsd",
        "gini_a",
        "n_eff",
    )
    ALL_KEYS = SCALE_KEYS + ("n_pos",)

    def assertMetricClose(self, actual, expected, tol=1e-10):
        self.assertTrue(math.isfinite(actual), f"non-finite metric {actual!r}")
        scale = max(1.0, abs(actual), abs(expected))
        self.assertLessEqual(
            abs(actual - expected),
            tol * scale,
            f"expected {expected!r}, got {actual!r}, diff {actual - expected!r}",
        )

    def assertResultClose(self, actual, expected, keys=None, tol=1e-10):
        for key in keys or self.ALL_KEYS:
            self.assertMetricClose(actual[key], expected[key], tol)

    def make_fixture(self, seed=20261209, n=80, n_bins=8, zero_count=2):
        rng = random.Random(seed)
        a = [rng.randrange(n_bins) for _ in range(n)]
        b = [rng.randrange(n_bins) for _ in range(n)]
        w = [rng.uniform(0.1, 3.0) for _ in range(n)]
        for index in rng.sample(range(n), zero_count):
            w[index] = 0.0
        return a, b, w

    def test_matches_independent_oracle_on_random_fixtures(self):
        for seed in range(8):
            a, b, w = self.make_fixture(seed=1000 + seed, n=240, n_bins=16)
            expected = reference_analyze(a, b, w, 16)
            actual = histstat.analyze(a, b, w, n_bins=16)
            self.assertResultClose(actual, expected, tol=2e-10)
            self.assertGreaterEqual(actual["mi"], 0.0)
            self.assertGreaterEqual(actual["nmi"], 0.0)
            self.assertLessEqual(actual["nmi"], 1.0)
            self.assertGreaterEqual(actual["jsd"], 0.0)
            self.assertLessEqual(actual["jsd"], math.log(2.0) + 1e-12)

    def test_common_weight_scale_is_invariant(self):
        a, b, w = self.make_fixture(seed=77, n=64, n_bins=8, zero_count=1)
        base = histstat.analyze(a, b, w, n_bins=8)
        scales = (1e-300, 1e-200, 1e-50, 1e-12, 1.0, 1e12, 1e50, 1e200, 1e300)
        for scale in scales:
            scaled_w = [value * scale for value in w]
            self.assertTrue(all(math.isfinite(value) for value in scaled_w))
            scaled = histstat.analyze(a, b, scaled_w, n_bins=8)
            self.assertResultClose(scaled, base, keys=self.SCALE_KEYS, tol=1e-10)
            self.assertEqual(scaled["n_pos"], base["n_pos"])

    def test_row_shuffle_is_invariant(self):
        a, b, w = self.make_fixture(seed=88, n=120, n_bins=12, zero_count=3)
        base = histstat.analyze(a, b, w, n_bins=12)
        order = list(range(len(a)))
        random.Random(909).shuffle(order)
        shuffled = histstat.analyze(
            [a[i] for i in order],
            [b[i] for i in order],
            [w[i] for i in order],
            n_bins=12,
        )
        self.assertResultClose(shuffled, base, tol=1e-12)

    def test_consistent_category_relabel_is_invariant(self):
        n_bins = 10
        a, b, w = self.make_fixture(seed=99, n=150, n_bins=n_bins, zero_count=2)
        base = histstat.analyze(a, b, w, n_bins=n_bins)
        permutation = list(range(n_bins))
        random.Random(31337).shuffle(permutation)
        relabeled = histstat.analyze(
            [permutation[x] for x in a],
            [permutation[x] for x in b],
            w,
            n_bins=n_bins,
        )
        self.assertResultClose(relabeled, base, tol=1e-12)

    def test_swapping_distributions_preserves_symmetric_metrics(self):
        a, b, w = self.make_fixture(seed=101, n=100, n_bins=8, zero_count=1)
        forward = histstat.analyze(a, b, w, n_bins=8)
        backward = histstat.analyze(b, a, w, n_bins=8)

        for key in ("h_ab", "mi", "nmi", "jsd", "n_eff", "n_pos"):
            self.assertMetricClose(backward[key], forward[key], tol=1e-12)
        self.assertMetricClose(backward["h_a"], forward["h_b"], tol=1e-12)
        self.assertMetricClose(backward["h_b"], forward["h_a"], tol=1e-12)

    def test_zero_weights_are_completely_inert(self):
        a, b, w = self.make_fixture(seed=202, n=90, n_bins=6, zero_count=8)
        with_zeros = histstat.analyze(a, b, w, n_bins=6)
        positive = [(x, y, z) for x, y, z in zip(a, b, w) if z != 0.0]
        filtered = histstat.analyze(
            [x for x, _, _ in positive],
            [y for _, y, _ in positive],
            [z for _, _, z in positive],
            n_bins=6,
        )
        self.assertResultClose(with_zeros, filtered, tol=1e-15)
        self.assertEqual(with_zeros["n_pos"], len(positive))
        self.assertEqual(with_zeros["n_pos"], sum(1 for z in w if z > 0.0))

    def test_array_inputs_match_list_inputs(self):
        a, b, w = self.make_fixture(seed=303, n=70, n_bins=7, zero_count=2)
        from_lists = histstat.analyze(a, b, w, n_bins=7)
        from_arrays = histstat.analyze(
            array.array("i", a),
            array.array("i", b),
            array.array("d", w),
            n_bins=7,
        )
        self.assertResultClose(from_arrays, from_lists, tol=1e-15)
        self.assertIsInstance(from_arrays["n_pos"], int)

    def test_single_support_and_empty_bins(self):
        # A is constant; B uses only bins 0 and 1 while n_bins is larger.
        a = [0, 0, 0]
        b = [0, 1, 0]
        w = [1.0, 1.0, 1.0]
        r2 = histstat.analyze(a, b, w, n_bins=2)
        r4 = histstat.analyze(a, b, w, n_bins=4)

        self.assertEqual(r2["h_a"], 0.0)
        self.assertEqual(r2["gini_a"], 0.0)
        self.assertEqual(r2["mi"], 0.0)
        self.assertEqual(r2["nmi"], 0.0)
        self.assertGreater(r2["jsd"], 0.0)
        self.assertLessEqual(r2["jsd"], math.log(2.0) + 1e-12)
        self.assertMetricClose(r2["n_eff"], 3.0)
        self.assertResultClose(r4, r2, tol=1e-15)

        same_constant = histstat.analyze([0, 0], [0, 0], [1.0, 1.0], n_bins=3)
        self.assertEqual(same_constant["h_a"], 0.0)
        self.assertEqual(same_constant["h_b"], 0.0)
        self.assertEqual(same_constant["h_ab"], 0.0)
        self.assertEqual(same_constant["mi"], 0.0)
        self.assertEqual(same_constant["nmi"], 0.0)
        self.assertEqual(same_constant["jsd"], 0.0)
        self.assertEqual(same_constant["gini_a"], 0.0)
        self.assertMetricClose(same_constant["n_eff"], 2.0)

        different_constants = histstat.analyze(
            [0, 0], [1, 1], [1.0, 1.0], n_bins=2
        )
        self.assertEqual(different_constants["nmi"], 0.0)
        self.assertMetricClose(different_constants["jsd"], math.log(2.0), tol=1e-12)

    def test_near_independent_mi_is_nonnegative(self):
        rng = random.Random(404)
        for _ in range(20):
            n = 500
            n_bins = 32
            a = [rng.randrange(n_bins) for _ in range(n)]
            b = [rng.randrange(n_bins) for _ in range(n)]
            w = [rng.uniform(0.25, 2.0) for _ in range(n)]
            r = histstat.analyze(a, b, w, n_bins=n_bins)
            self.assertGreaterEqual(r["mi"], 0.0)
            self.assertGreaterEqual(r["nmi"], 0.0)
            self.assertLessEqual(r["nmi"], 1.0 + 1e-12)

    def test_invalid_inputs_raise_value_error(self):
        valid_a = [0, 1]
        valid_b = [0, 1]
        valid_w = [1.0, 1.0]

        invalid_calls = [
            ([], [], []),
            ([0], [0], [1.0, 1.0]),
            ([0, 1], [0], [1.0, 1.0]),
            ([0, 1], [0, 1], [1.0]),
            (valid_a, valid_b, valid_w, 0),
            (valid_a, valid_b, valid_w, 257),
            ([-1, 0], valid_b, valid_w),
            ([2, 0], valid_b, valid_w),
            (valid_a, [-1, 0], valid_w),
            (valid_a, [2, 0], valid_w),
            (valid_a, valid_b, [-1.0, 1.0]),
            (valid_a, valid_b, [float("nan"), 1.0]),
            (valid_a, valid_b, [float("inf"), 1.0]),
            (valid_a, valid_b, [float("-inf"), 1.0]),
            (valid_a, valid_b, [0.0, 0.0]),
            ([5, 5], [0, 1], [0.0, 0.0]),
        ]
        for call in invalid_calls:
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    histstat.analyze(*call[:3], n_bins=call[3] if len(call) > 3 else 2)

        with self.assertRaises(ValueError):
            histstat.analyze(valid_a, valid_b, valid_w, n_bins=32.0)


if __name__ == "__main__":
    unittest.main()
