import math
from pathlib import Path
import random
import tempfile
import unittest

import ineqstat


def _sample(rows=3000, groups=8, seed=17):
    rng = random.Random(seed)
    out = []
    for i in range(rows):
        g = float(i % groups)
        y = 1.0 + rng.expovariate(0.1) * (1.0 + (i % groups))
        w = 0.0 if i % 29 == 0 else 0.5 + rng.random() * 4.0
        out.extend((g, y, w))
    return out


def _scaled(rows, value_scale, weight_scale, group_map=None):
    out = []
    for i in range(0, len(rows), 3):
        g, y, w = rows[i], rows[i + 1], rows[i + 2]
        if group_map is not None:
            g = float(group_map[int(g)])
        out.extend((g, y * value_scale, w * weight_scale))
    return out


def _replicated(rows, factor):
    return list(rows) * factor


def _permuted(rows, seed=99):
    recs = [rows[i:i + 3] for i in range(0, len(rows), 3)]
    rng = random.Random(seed)
    rng.shuffle(recs)
    return [v for rec in recs for v in rec]


INDEX_KEYS = (
    "gini", "theil_t", "theil_t_between", "theil_t_within",
    "theil_l", "theil_l_between", "theil_l_within", "atkinson",
)


class BasicInequalityTests(unittest.TestCase):
    def test_equal_values_single_group(self):
        rows = [
            0.0, 25.0, 1.0,
            0.0, 25.0, 1.0,
            0.0, 25.0, 1.0,
            0.0, 25.0, 1.0,
        ]
        res = ineqstat.audit(rows, epsilon=0.5)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 4)
        self.assertEqual(res["positive"], 4)
        self.assertEqual(res["active_groups"], 1)
        self.assertAlmostEqual(res["mean"], 25.0, places=9)
        self.assertAlmostEqual(res["theil_t"], 0.0, places=9)
        self.assertAlmostEqual(res["theil_l"], 0.0, places=9)
        self.assertAlmostEqual(res["atkinson"], 0.0, places=9)
        self.assertAlmostEqual(res["gini"], 0.0, places=9)
        self.assertAlmostEqual(res["lorenz_deciles"][-1], 1.0, places=9)

    def test_file_roundtrip_two_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            ineqstat.generate(p, rows=60, groups=3, seed=7)
            res = ineqstat.audit_file(p, epsilon=0.5)
            self.assertTrue(res["ok"])
            self.assertEqual(res["n"], 60)
            self.assertGreater(res["gini"], 0.0)
            self.assertLess(res["gini"], 1.0)
            self.assertGreater(res["theil_t"], 0.0)
            self.assertGreater(res["atkinson"], 0.0)
            self.assertAlmostEqual(res["lorenz_deciles"][-1], 1.0, places=9)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, -5.0, 1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0, -1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0, 1.0], epsilon=1.0)


class InvarianceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = ineqstat.audit(_sample(), epsilon=0.5)

    def _assert_indices_equal(self, other, tol=1e-10):
        for key in INDEX_KEYS:
            a, b = self.base[key], other[key]
            self.assertIsNotNone(a)
            self.assertIsNotNone(b)
            self.assertTrue(math.isfinite(b), key)
            self.assertLessEqual(abs(a - b), tol * (1.0 + abs(a)), key)
        for d, (x, y) in enumerate(zip(self.base["lorenz_deciles"],
                                       other["lorenz_deciles"])):
            self.assertLessEqual(abs(x - y), tol, f"lorenz[{d}]")
        self.assertEqual(self.base["active_groups"], other["active_groups"])
        self.assertEqual(self.base["positive"], other["positive"])

    def test_value_unit_scaling(self):
        for scale in (1e-300, 1e-12, 1e-4, 1e4, 1e12, 1e200):
            rows = _scaled(_sample(), scale, 1.0)
            self._assert_indices_equal(ineqstat.audit(rows, epsilon=0.5))

    def test_weight_global_scaling(self):
        for scale in (1e-300, 1e-50, 1e50, 1e200):
            rows = _scaled(_sample(), 1.0, scale)
            self._assert_indices_equal(ineqstat.audit(rows, epsilon=0.5))

    def test_combined_extreme_scaling(self):
        rows = _scaled(_sample(), 1e250, 1e-200)
        self._assert_indices_equal(ineqstat.audit(rows, epsilon=0.5))
        rows = _scaled(_sample(), 1e-250, 1e200)
        self._assert_indices_equal(ineqstat.audit(rows, epsilon=0.5))

    def test_population_replication(self):
        rows = _replicated(_sample(rows=500), 7)
        ref = ineqstat.audit(_sample(rows=500), epsilon=0.5)
        got = ineqstat.audit(rows, epsilon=0.5)
        for key in INDEX_KEYS:
            self.assertAlmostEqual(ref[key], got[key], places=10, msg=key)

    def test_row_permutation_and_group_renumber(self):
        rows = _permuted(_sample())
        self._assert_indices_equal(ineqstat.audit(rows, epsilon=0.5))
        mapping = {g: 4095 - g for g in range(8)}
        rows = _scaled(_sample(), 1.0, 1.0, group_map=mapping)
        self._assert_indices_equal(ineqstat.audit(rows, epsilon=0.5))

    def test_many_tied_values_stable(self):
        rows = []
        for i in range(2000):
            rows.extend((float(i % 4), 10.0 if i % 3 else 12.0, 1.0 + (i % 5)))
        ref = ineqstat.audit(rows, epsilon=0.5)
        got = ineqstat.audit(_permuted(rows), epsilon=0.5)
        for key in INDEX_KEYS:
            self.assertAlmostEqual(ref[key], got[key], places=12, msg=key)
        for a, b in zip(ref["lorenz_deciles"], got["lorenz_deciles"]):
            self.assertLessEqual(abs(a - b), 1e-12)


class DecompositionTests(unittest.TestCase):
    def test_theil_additivity_with_and_without_zeros(self):
        for with_zero in (False, True):
            rows = _sample(rows=1500, seed=23)
            if with_zero:
                rows[1] = 0.0
                rows[7] = 0.0
            res = ineqstat.audit(rows, epsilon=0.5)
            self.assertAlmostEqual(
                res["theil_t"],
                res["theil_t_between"] + res["theil_t_within"], places=12)
            if with_zero:
                self.assertIsNone(res["theil_l"])
                self.assertIsNone(res["theil_l_between"])
                self.assertIsNone(res["theil_l_within"])
            else:
                self.assertAlmostEqual(
                    res["theil_l"],
                    res["theil_l_between"] + res["theil_l_within"], places=12)

    def test_lorenz_interpolation_monotone_and_endpoint(self):
        res = ineqstat.audit(_sample(rows=800), epsilon=0.5)
        dec = res["lorenz_deciles"]
        self.assertAlmostEqual(dec[-1], 1.0, places=12)
        for prev, cur in zip(dec, dec[1:]):
            self.assertGreaterEqual(cur, prev - 1e-15)
            self.assertGreaterEqual(cur, 0.0)
            self.assertLessEqual(cur, 1.0)

    def test_lorenz_known_piecewise_case(self):
        # two equal-weight records: income shares 0.25 and 0.75
        rows = [0.0, 10.0, 1.0, 0.0, 30.0, 1.0]
        res = ineqstat.audit(rows, epsilon=0.5)
        dec = res["lorenz_deciles"]
        # p = 0.5 sits on the boundary between records -> L = 0.25
        self.assertAlmostEqual(dec[4], 0.25, places=12)
        # p = 0.2 is 40% through the first record -> L = 0.25 * 0.4 = 0.1
        self.assertAlmostEqual(dec[1], 0.1, places=12)
        self.assertAlmostEqual(dec[9], 1.0, places=12)


class ZeroAndRejectionTests(unittest.TestCase):
    def test_zero_values_defined_indices_survive(self):
        rows = [0.0, 0.0, 1.0, 0.0, 10.0, 2.0, 1.0, 40.0, 1.0]
        res = ineqstat.audit(rows, epsilon=0.5)
        self.assertTrue(math.isfinite(res["gini"]))
        self.assertTrue(math.isfinite(res["theil_t"]))
        self.assertIsNone(res["theil_l"])
        self.assertIsNone(res["theil_l_between"])
        self.assertIsNone(res["theil_l_within"])
        self.assertAlmostEqual(res["lorenz_deciles"][-1], 1.0, places=12)

    def test_atkinson_limit_equals_one_for_epsilon_above_one(self):
        rows = [0.0, 0.0, 1.0, 0.0, 10.0, 2.0, 1.0, 40.0, 1.0]
        res = ineqstat.audit(rows, epsilon=2.0)
        self.assertAlmostEqual(res["atkinson"], 1.0, places=12)
        res2 = ineqstat.audit(rows, epsilon=0.5)
        self.assertTrue(math.isfinite(res2["atkinson"]))
        self.assertLess(res2["atkinson"], 1.0)

    def test_zero_weight_rows_ignored(self):
        rows = [
            5.0, 0.0, 0.0,
            0.0, 10.0, 1.0,
            0.0, 20.0, 1.0,
            1.0, 30.0, 1.0,
            1.0, 99.0, 0.0,
        ]
        res = ineqstat.audit(rows, epsilon=0.5)
        self.assertEqual(res["n"], 5)
        self.assertEqual(res["positive"], 3)
        self.assertEqual(res["active_groups"], 2)

    def test_all_zero_weights_rejected(self):
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0, 0.0, 1.0, 20.0, 0.0])

    def test_all_zero_values_rejected(self):
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 0.0, 1.0, 1.0, 0.0, 2.0])

    def test_illegal_records_and_epsilon(self):
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, float("nan"), 1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, float("inf"), 1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([-1.0, 10.0, 1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([4096.0, 10.0, 1.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([1.5, 10.0, 1.0])
        for bad_eps in (0.0, -0.5, 11.0, 1.0, float("nan")):
            with self.assertRaises(ValueError):
                ineqstat.audit([0.0, 10.0, 1.0], epsilon=bad_eps)
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0, 1.0], shard_rows=0)

    def test_bad_length_rejected(self):
        with self.assertRaises(ValueError):
            ineqstat.audit([0.0, 10.0])
        with self.assertRaises(ValueError):
            ineqstat.audit([])

    def test_more_than_32_groups_supported_up_to_4095(self):
        rows = []
        for g in range(64):
            rows.extend((float(g * 60), 5.0 + g, 1.0))
        res = ineqstat.audit(rows, epsilon=0.5)
        self.assertEqual(res["active_groups"], 64)
        rows.extend((4095.0, 50.0, 1.0))
        self.assertEqual(ineqstat.audit(rows, epsilon=0.5)["active_groups"], 65)

    def test_file_header_and_trailing_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "x.bin"
            ineqstat.generate(p, rows=40, groups=4, seed=3)
            self.assertTrue(ineqstat.audit_file(p)["ok"])
            raw = p.read_bytes()
            bad = Path(tmp) / "trunc.bin"
            bad.write_bytes(raw[:-8])
            with self.assertRaises(ValueError):
                ineqstat.audit_file(bad)
            trail = Path(tmp) / "trail.bin"
            trail.write_bytes(raw + b"\x00")
            with self.assertRaises(ValueError):
                ineqstat.audit_file(trail)


if __name__ == "__main__":
    unittest.main()
