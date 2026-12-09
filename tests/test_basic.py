from pathlib import Path
import math
import tempfile
import unittest

import anovastat


class BasicAnovaTests(unittest.TestCase):
    def test_unit_weights_three_groups(self):
        rows = [
            0.0, 10.0, 1.0,
            0.0, 12.0, 1.0,
            0.0, 14.0, 1.0,
            1.0, 20.0, 1.0,
            1.0, 22.0, 1.0,
            1.0, 24.0, 1.0,
            2.0, 30.0, 1.0,
            2.0, 32.0, 1.0,
            2.0, 34.0, 1.0,
        ]
        res = anovastat.audit(rows)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 9)
        self.assertEqual(res["positive"], 9)
        self.assertEqual(res["active_groups"], 3)
        self.assertAlmostEqual(res["grand_mean"], 22.0, places=9)
        self.assertAlmostEqual(res["var_total"], res["var_between"] + res["var_within"], places=9)
        self.assertGreater(res["f_classic"], 10.0)
        self.assertGreater(res["welch_f"], 10.0)
        self.assertGreater(res["max_pairwise_g"], 5.0)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            anovastat.generate(p, rows=90, groups=3, seed=9)
            res = anovastat.audit_file(p)
            self.assertTrue(res["ok"])
            self.assertEqual(res["n"], 90)
            self.assertGreater(res["eta_sq"], 0.0)
            self.assertLess(res["eta_sq"], 1.0)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            anovastat.audit([0.0, 1.0, 1.0, 0.0, 2.0, 1.0])
        with self.assertRaises(ValueError):
            anovastat.audit([0.0, 1.0, -1.0, 1.0, 2.0, 1.0])


class StabilityAuditTests(unittest.TestCase):
    BASE_RECORDS = [
        (0, 10.0, 1.0),
        (0, 12.0, 2.0),
        (0, 14.0, 1.0),
        (1, 20.0, 1.0),
        (1, 25.0, 2.0),
        (1, 30.0, 1.0),
        (2, 40.0, 2.0),
        (2, 44.0, 2.0),
    ]
    DIMENSIONLESS = (
        "eta_sq",
        "f_classic",
        "omega_sq",
        "welch_f",
        "welch_df2",
        "max_pairwise_g",
    )

    def flat(self, records):
        return [value for record in records for value in record]

    def transform_records(self, *, y=None, weight=None, group=None):
        out = []
        for g, yv, wv in self.BASE_RECORDS:
            ng = group(g) if group else g
            ny = y(yv) if y else yv
            nw = weight(wv) if weight else wv
            out.append((ng, ny, nw))
        return out

    def assert_stats_close(self, expected, actual, rel_tol=2e-12, abs_tol=1e-10):
        self.assertEqual(expected["active_groups"], actual["active_groups"])
        self.assertEqual(expected["positive"], actual["positive"])
        self.assertEqual(expected["n"], actual["n"])
        for key in self.DIMENSIONLESS:
            ev = expected[key]
            av = actual[key]
            self.assertIsNotNone(ev, f"{key} expected non-null")
            self.assertIsNotNone(av, f"{key} unexpectedly null")
            self.assertTrue(
                math.isclose(ev, av, rel_tol=rel_tol, abs_tol=abs_tol),
                f"{key}: {ev!r} != {av!r}",
            )
        self.assertTrue(
            math.isclose(
                actual["var_total"],
                actual["var_between"] + actual["var_within"],
                rel_tol=1e-12,
                abs_tol=1e-9,
            )
        )
        self.assertGreaterEqual(actual["var_total"], 0.0)
        self.assertGreaterEqual(actual["var_between"], 0.0)
        self.assertGreaterEqual(actual["var_within"], 0.0)

    def test_offset_scale_sign_and_weight_scaling_invariance(self):
        base = anovastat.audit(self.flat(self.BASE_RECORDS))
        self.assertIsNotNone(base["welch_f"])

        shifted = self.transform_records(y=lambda v: v + 1_000_000_000.0)
        shifted_res = anovastat.audit(self.flat(shifted))
        self.assert_stats_close(base, shifted_res)
        self.assertAlmostEqual(
            shifted_res["grand_mean"], base["grand_mean"] + 1_000_000_000.0,
            delta=1e-5,
        )
        for factor in (10.0, 0.1, -1.0, -3.0):
            scaled = self.transform_records(y=lambda v, f=factor: v * f)
            self.assert_stats_close(base, anovastat.audit(self.flat(scaled)))

        for factor in (1e300, 1e200, 1e-200, 1e-300, 0.25, 7.0):
            weighted = self.transform_records(weight=lambda w, f=factor: w * f)
            res = anovastat.audit(self.flat(weighted))
            self.assertTrue(
                math.isclose(res["n_eff"], base["n_eff"], rel_tol=1e-12),
                f"n_eff {res['n_eff']!r} != {base['n_eff']!r}",
            )
            self.assert_stats_close(base, res, rel_tol=1e-10, abs_tol=1e-8)

    def test_order_shard_and_sparse_group_remap_invariance(self):
        base = anovastat.audit(self.flat(self.BASE_RECORDS))
        records = list(self.BASE_RECORDS)

        for shard_rows in (1, 2, 3, 7, 16, 4096):
            res = anovastat.audit(
                self.flat(records), shard_rows=shard_rows
            )
            self.assertEqual(res, base)

        import random as random_module

        rng = random_module.Random(20261209)
        permuted = records[:]
        rng.shuffle(permuted)
        permuted_res = anovastat.audit(self.flat(permuted))
        self.assert_stats_close(base, permuted_res, rel_tol=1e-12, abs_tol=1e-10)

        reverse_res = anovastat.audit(self.flat(list(reversed(records))))
        self.assert_stats_close(base, reverse_res, rel_tol=1e-12, abs_tol=1e-10)

        remap = {0: 20, 1: 4095, 2: 1000}
        sparse = self.transform_records(group=lambda g: remap[g])
        sparse_res = anovastat.audit(self.flat(sparse))
        self.assertEqual(sparse_res["active_groups"], 3)
        self.assert_stats_close(base, sparse_res)

    def test_zero_weights_are_ignored_but_validated(self):
        records = [
            (0, 10.0, 1.0),
            (0, 12.0, 1.0),
            (1, 20.0, 1.0),
            (1, 22.0, 1.0),
            (100, 1000.0, 0.0),
            (100, 1001.0, 0.0),
        ]
        res = anovastat.audit(self.flat(records))
        self.assertEqual(res["n"], 6)
        self.assertEqual(res["positive"], 4)
        self.assertEqual(res["active_groups"], 2)
        self.assertAlmostEqual(res["grand_mean"], 16.0, places=12)
        self.assertAlmostEqual(res["var_within"], 1.0, places=10)
        self.assertAlmostEqual(res["var_between"], 25.0, places=10)

        with self.assertRaises(ValueError):
            anovastat.audit([4096.0, 1.0, 0.0, 0.0, 1.0, 1.0, 1.0, 2.0, 1.0])
        with self.assertRaises(ValueError):
            anovastat.audit([0.0, 1.0, 0.0, 1.0, 2.0, 0.0])
        with self.assertRaises(ValueError):
            anovastat.audit([0.0, 1.0, 1.0, 0.0, 2.0, 1.0, 1.0, 3.0, 0.0])

    def test_degenerate_groups_return_null_welch(self):
        singleton_and_constant = [
            (0, 10.0, 1.0),
            (0, 10.0, 2.0),
            (1, 20.0, 1.0),
            (2, 30.0, 1.0),
            (2, 32.0, 1.0),
        ]
        res = anovastat.audit(self.flat(singleton_and_constant))
        self.assertIsNone(res["welch_f"])
        self.assertIsNone(res["welch_df2"])
        self.assertIsNotNone(res["f_classic"])
        self.assertIsNotNone(res["max_pairwise_g"])

        all_constant = [
            (0, 10.0, 1.0), (0, 10.0, 1.0),
            (1, 20.0, 1.0), (1, 20.0, 1.0),
            (2, 30.0, 1.0), (2, 30.0, 1.0),
        ]
        res = anovastat.audit(self.flat(all_constant))
        self.assertEqual(res["var_within"], 0.0)
        self.assertAlmostEqual(res["eta_sq"], 1.0, places=12)
        self.assertIsNone(res["f_classic"])
        self.assertEqual(res["omega_sq"], 1.0)
        self.assertIsNone(res["welch_f"])
        self.assertIsNone(res["welch_df2"])
        self.assertIsNone(res["max_pairwise_g"])

        all_same = [
            (0, 10.0, 1.0), (0, 10.0, 1.0),
            (1, 10.0, 1.0), (1, 10.0, 1.0),
        ]
        res = anovastat.audit(self.flat(all_same))
        self.assertEqual(res["var_total"], 0.0)
        self.assertEqual(res["eta_sq"], 0.0)
        self.assertEqual(res["f_classic"], 0.0)
        self.assertEqual(res["omega_sq"], 0.0)
        self.assertIsNone(res["welch_f"])
        self.assertIsNone(res["max_pairwise_g"])

    def test_file_rejects_trailing_bytes_and_bad_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.bin"
            anovastat.generate(path, rows=12, groups=3, seed=11)
            self.assertTrue(anovastat.audit_file(path)["ok"])

            raw = path.read_bytes()
            trailing = Path(tmp) / "trailing.bin"
            trailing.write_bytes(raw + b"\0")
            with self.assertRaises(ValueError):
                anovastat.audit_file(trailing)

            bad_magic = Path(tmp) / "magic.bin"
            bad_magic.write_bytes(b"ANVST02\0" + raw[8:])
            with self.assertRaises(ValueError):
                anovastat.audit_file(bad_magic)

            truncated = Path(tmp) / "truncated.bin"
            truncated.write_bytes(raw[:-1])
            with self.assertRaises(ValueError):
                anovastat.audit_file(truncated)

            with self.assertRaises(OSError):
                anovastat.audit_file(Path(tmp) / "missing.bin")


if __name__ == "__main__":
    unittest.main()
