import math
import random
import struct
import tempfile
import unittest
from pathlib import Path

from isostat import audit, audit_file, generate
from tests.reference import reference

MAGIC = b"ISOR01\0\0"


def write_bin(path, records, layout=0):
    rec = struct.Struct("<ddQ") if layout == 1 else struct.Struct("<ddd")
    with open(path, "wb") as f:
        f.write(struct.pack("<8sQQ", MAGIC, len(records), layout))
        for r in records:
            if layout == 1:
                f.write(rec.pack(r[0], r[1], int(r[2])))
            else:
                f.write(rec.pack(r[0], r[1], float(r[2])))


def flatten(records):
    out = []
    for x, y, w in records:
        out.extend((x, y, w))
    return out


def stats(rep):
    return {k: rep[k] for k in ("blocks", "rmse", "r2", "fit_min", "fit_max")}


def close5(a, b, rel=1e-11, abs_=1e-12):
    for k in ("blocks",):
        if a[k] != b[k]:
            return False
    if (a["r2"] is None) != (b["r2"] is None):
        return False
    for k in ("rmse", "fit_min", "fit_max"):
        if not math.isclose(a[k], b[k], rel_tol=rel, abs_tol=abs_):
            return False
    if a["r2"] is not None and not math.isclose(a["r2"], b["r2"], rel_tol=1e-10, abs_tol=1e-11):
        return False
    return True


class KernelCorrectness(unittest.TestCase):
    def setUp(self):
        random.seed(42)

    def test_matches_reference_random(self):
        for trial in range(12):
            n = random.randint(1, 120)
            recs = [(random.randint(-4, 4) + 0.0,
                     random.uniform(-5, 5),
                     random.choice([0.0, 0.0, 1.0, 2.0, 3.7, 0.25]))
                    for _ in range(n)]
            rep = audit(flatten(recs))
            exp = reference(flatten(recs))
            self.assertTrue(close5(stats(rep), exp), (stats(rep), exp))
            self.assertEqual(rep["positive"],
                             sum(1 for r in recs if r[2] > 0))

    def test_tied_x_share_fit_and_order_independent(self):
        # the two x=1 rows must be pooled to their weighted mean (5.0), which
        # stays above the x=2 value 1.0, forcing one merged block
        recs = [(1.0, 0.0, 1.0), (1.0, 10.0, 1.0), (2.0, 1.0, 1.0)]
        base = stats(audit(flatten(recs)))
        perms = [recs, recs[::-1], [recs[1], recs[2], recs[0]],
                 [recs[2], recs[0], recs[1]]]
        for p in perms:
            self.assertEqual(stats(audit(flatten(p))), base)
        self.assertEqual(base["blocks"], 1)
        self.assertEqual(base["fit_min"], base["fit_max"])
        self.assertAlmostEqual(base["fit_min"], 11.0 / 3.0, places=14)
        exp = reference(flatten(recs))
        self.assertTrue(close5(base, exp))

    def test_tie_heavy_bitwise_stable(self):
        recs = []
        for gx in range(8):
            for _ in range(25):
                recs.append((float(gx // 2),
                             random.uniform(-3, 3),
                             random.choice([0.5, 1.0, 2.0, 4.0])))
        canonical = audit(flatten(recs), shard_rows=4096)
        expected = tuple(canonical[k] for k in
                         ("blocks", "rmse", "r2", "fit_min", "fit_max"))
        for _ in range(8):
            shuffled = recs[:]
            random.shuffle(shuffled)
            for shard in (1, 17, 512):
                got = audit(flatten(shuffled), shard_rows=shard)
                self.assertEqual(
                    tuple(got[k] for k in
                          ("blocks", "rmse", "r2", "fit_min", "fit_max")),
                    expected)

    def test_equal_adjacent_means_merge_blocks(self):
        # two groups whose weighted means are exactly equal
        recs = [(0.0, 1.0, 1.0), (0.0, 3.0, 1.0),
                (1.0, 2.0, 2.0)]
        rep = audit(flatten(recs))
        self.assertEqual(rep["blocks"], 1)
        self.assertEqual(rep["fit_min"], rep["fit_max"])

    def test_permutation_invariant_many_shards(self):
        recs = [(random.randint(-6, 6) + 0.0, random.gauss(0, 3),
                 random.uniform(0.1, 4.0)) for _ in range(300)]
        base = stats(audit(flatten(recs), shard_rows=4096))
        for shard in (1, 2, 3, 7, 13, 257, 100000):
            self.assertEqual(stats(audit(flatten(recs), shard_rows=shard)), base)
        for _ in range(6):
            shuffled = recs[:]
            random.shuffle(shuffled)
            self.assertEqual(stats(audit(flatten(shuffled))), base)

    def test_atom_split_merge_equivalence(self):
        recs = [(1.0, 2.0, 3.0), (2.0, 1.0, 1.0), (3.0, 4.0, 2.0)]
        split = [(1.0, 2.0, 1.5), (1.0, 2.0, 1.5), (2.0, 1.0, 1.0),
                 (3.0, 4.0, 0.7), (3.0, 4.0, 1.3)]
        self.assertEqual(stats(audit(flatten(recs))), stats(audit(flatten(split))))

    def test_zero_weight_rows_ignored_but_counted(self):
        recs = [(1.0, 5.0, 1.0), (2.0, 6.0, 1.0)]
        with_out = audit(flatten(recs))
        mixed = [(9.0, 1e9, 0.0), (1.0, 5.0, 1.0),
                 (-7.0, -1e9, 0.0), (2.0, 6.0, 1.0), (4.0, 0.0, 0.0)]
        with_in = audit(flatten(mixed))
        self.assertEqual(stats(with_in), stats(with_out))
        self.assertEqual(with_in["n"], 5)
        self.assertEqual(with_in["positive"], 2)

    def test_strict_monotone_x_transform(self):
        recs = [(random.uniform(-3, 3), random.uniform(-3, 3),
                 random.uniform(0.2, 5.0)) for _ in range(200)]
        base = stats(audit(flatten(recs)))
        transforms = [
            lambda x: x + 1e7,
            lambda x: x * 1e9 + 3.0,
            lambda x: x ** 3,
            lambda x: math.exp(x),
        ]
        for tf in transforms:
            moved = [(tf(x), y, w) for x, y, w in recs]
            self.assertTrue(close5(stats(audit(flatten(moved))), base))

    def test_y_shift_and_scale(self):
        recs = [(random.uniform(-3, 3), random.uniform(-3, 3),
                 random.uniform(0.2, 5.0)) for _ in range(200)]
        base = audit(flatten(recs))
        for c in (10.0, 1e9, -1e10):
            shifted = audit(flatten([(x, y + c, w) for x, y, w in recs]))
            self.assertEqual(shifted["blocks"], base["blocks"])
            self.assertTrue(math.isclose(shifted["rmse"], base["rmse"],
                                         rel_tol=1e-10, abs_tol=abs(c) * 1e-15 + 1e-12))
            self.assertTrue(math.isclose(shifted["r2"], base["r2"],
                                         rel_tol=1e-8, abs_tol=1e-8))
            self.assertTrue(math.isclose(shifted["fit_min"], base["fit_min"] + c,
                                         rel_tol=1e-11, abs_tol=abs(c) * 1e-14))
            self.assertTrue(math.isclose(shifted["fit_max"], base["fit_max"] + c,
                                         rel_tol=1e-11, abs_tol=abs(c) * 1e-14))
        for s in (1e6, 1e-8, 1234.5):
            scaled = audit(flatten([(x, y * s, w) for x, y, w in recs]))
            self.assertEqual(scaled["blocks"], base["blocks"])
            self.assertAlmostEqual(scaled["r2"], base["r2"], places=9)
            self.assertAlmostEqual(scaled["rmse"], base["rmse"] * s, places=8)
            self.assertAlmostEqual(scaled["fit_min"], base["fit_min"] * s, places=8)
            self.assertAlmostEqual(scaled["fit_max"], base["fit_max"] * s, places=8)

    def test_weight_scale_invariance(self):
        recs = [(random.uniform(-3, 3), random.uniform(-3, 3),
                 random.uniform(0.1, 1.0)) for _ in range(150)]
        base = stats(audit(flatten(recs)))
        for s in (1e307, 1e-300, 7.0):
            moved = stats(audit(flatten([(x, y, w * s) for x, y, w in recs])))
            self.assertEqual(moved["blocks"], base["blocks"])
            for k in ("rmse", "fit_min", "fit_max"):
                self.assertAlmostEqual(moved[k], base[k], places=9)
            self.assertAlmostEqual(moved["r2"], base["r2"], places=9)


class NumericalStability(unittest.TestCase):
    def setUp(self):
        random.seed(7)

    def _base_records(self, n=200):
        return [(random.uniform(-4, 4), random.uniform(-4, 4),
                 random.uniform(0.1, 6.0)) for _ in range(n)]

    def test_high_baseline(self):
        recs = self._base_records()
        base = stats(audit(flatten(recs)))
        hi = stats(audit(flatten([(x, y + 1e9, w) for x, y, w in recs])))
        self.assertEqual(hi["blocks"], base["blocks"])
        self.assertAlmostEqual(hi["rmse"], base["rmse"], places=7)
        self.assertAlmostEqual(hi["fit_min"], base["fit_min"] + 1e9, delta=1e-4)
        self.assertAlmostEqual(hi["fit_max"], base["fit_max"] + 1e9, delta=1e-4)
        self.assertAlmostEqual(hi["r2"], base["r2"], places=7)

    def test_extreme_magnitudes(self):
        for s in (1e160, 1e-180):
            recs = [(random.uniform(-3, 3), random.uniform(-3, 3) * s,
                     random.uniform(0.1, 4.0)) for _ in range(120)]
            rep = audit(flatten(recs))
            self.assertTrue(math.isfinite(rep["rmse"]))
            self.assertTrue(math.isfinite(rep["fit_min"]))
            self.assertTrue(math.isfinite(rep["fit_max"]))
            ref = stats(audit(flatten([(x, y / s, w) for x, y, w in recs])))
            self.assertEqual(rep["blocks"], ref["blocks"])
            self.assertAlmostEqual(rep["rmse"] / s, ref["rmse"], places=8)
            self.assertAlmostEqual(rep["fit_min"] / s, ref["fit_min"], places=8)
            self.assertAlmostEqual(rep["fit_max"] / s, ref["fit_max"], places=8)

    def test_cross_sign_dynamic_range(self):
        recs = [(-3.0, -1e308, 1.0), (-2.0, 1e308, 1.0),
                (-1.0, -5e307, 2.0), (0.0, 5e307, 1.0),
                (1.0, 1e308, 3.0), (2.0, -1e308, 1.0)]
        rep = audit(flatten(recs))
        self.assertTrue(math.isfinite(rep["rmse"]))
        self.assertTrue(math.isfinite(rep["fit_min"]))
        self.assertTrue(math.isfinite(rep["fit_max"]))
        self.assertLessEqual(rep["fit_min"], rep["fit_max"])
        self.assertGreaterEqual(rep["blocks"], 1)
        # cross-check against the same problem at a representable scale
        small = [(x, y / 1e200, w) for x, y, w in recs]
        ref = audit(flatten(small))
        self.assertEqual(rep["blocks"], ref["blocks"])
        self.assertAlmostEqual(rep["fit_min"] / 1e200, ref["fit_min"], places=9)
        self.assertAlmostEqual(rep["fit_max"] / 1e200, ref["fit_max"], places=9)
        self.assertAlmostEqual(rep["rmse"] / 1e200, ref["rmse"], places=9)

    def test_huge_weights_no_overflow(self):
        recs = [(1.0, 1.0, 1e308), (2.0, 3.0, 1e308), (3.0, 2.0, 5e307)]
        rep = audit(flatten(recs))
        self.assertTrue(math.isfinite(rep["rmse"]))
        exp = reference(flatten([(x, y, w / 5e307) for x, y, w in recs]))
        self.assertTrue(close5(stats(rep), exp, rel=1e-9))

    def test_huge_weight_ratio_stays_finite(self):
        recs = [(1.0, 1.0, 1e308), (2.0, 2.0, 5e-324),
                (3.0, 3.0, 2.3e-308)]
        rep = audit(flatten(recs))
        self.assertTrue(math.isfinite(rep["rmse"]))
        self.assertTrue(math.isfinite(rep["fit_min"]))
        self.assertTrue(math.isfinite(rep["fit_max"]))
        # the groups are already monotone; the dominant row pins the first fit
        self.assertAlmostEqual(rep["fit_min"], 1.0, places=10)
        self.assertLessEqual(rep["fit_min"], rep["fit_max"])

    def test_sst_zero_returns_null_r2(self):
        recs = [(1.0, 7.0, 1.0), (2.0, 7.0, 2.0), (3.0, 7.0, 0.5)]
        rep = audit(flatten(recs))
        self.assertIsNone(rep["r2"])
        self.assertEqual(rep["blocks"], 1)
        self.assertEqual(rep["rmse"], 0.0)
        self.assertEqual(rep["fit_min"], 7.0)
        self.assertEqual(rep["fit_max"], 7.0)
        # with a zero-weight outlier too
        recs.append((4.0, -99.0, 0.0))
        rep2 = audit(flatten(recs))
        self.assertIsNone(rep2["r2"])
        self.assertEqual(rep2["fit_max"], 7.0)

    def test_all_zero_y_and_signed_zero_x(self):
        recs = [(0.0, 0.0, 1.0), (-0.0, 0.0, 2.0), (1.0, 0.0, 1.0)]
        rep = audit(flatten(recs))
        self.assertIsNone(rep["r2"])
        self.assertEqual(rep["blocks"], 1)
        self.assertEqual(rep["rmse"], 0.0)
        self.assertEqual(rep["fit_min"], 0.0)
        self.assertEqual(rep["fit_max"], 0.0)
        self.assertEqual(rep["positive"], 3)

    def test_perfect_monotone_zero_rmse(self):
        recs = [(float(i), float(i) * 2 + 1, 1.0 + (i % 5)) for i in range(50)]
        rep = audit(flatten(recs))
        self.assertEqual(rep["blocks"], 50)
        self.assertLessEqual(rep["rmse"], 1e-13)
        self.assertAlmostEqual(rep["r2"], 1.0, places=12)
        # exact arithmetic case must be exactly zero
        exact = audit([1.0, 1.0, 1.0, 2.0, 2.0, 2.0, 3.0, 3.0, 1.0])
        self.assertEqual(exact["rmse"], 0.0)


class FileAndLayout(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        random.seed(11)

    def tearDown(self):
        self.td.cleanup()

    def _recs(self, n=120):
        return [(random.randint(-5, 5) + 0.0, random.uniform(-4, 4),
                 random.randint(0, 6)) for _ in range(n)]

    def test_layouts_equivalent(self):
        recs = self._recs()
        p0 = self.dir / "a0.bin"
        p1 = self.dir / "a1.bin"
        write_bin(p0, [(x, y, float(w)) for x, y, w in recs], 0)
        write_bin(p1, recs, 1)
        r0 = stats(audit_file(p0))
        r1 = stats(audit_file(p1))
        self.assertEqual(r0, r1)
        exp = reference(flatten(recs))
        self.assertTrue(close5(r0, exp))

    def test_layout1_counts_up_to_2p53(self):
        big = 2 ** 53
        recs = [(1.0, 0.0, 1), (1.0, 4.0, big - 1), (2.0, 5.0, big)]
        p = self.dir / "big.bin"
        write_bin(p, recs, 1)
        rep = audit_file(p)
        self.assertEqual(rep["positive"], 3)
        self.assertAlmostEqual(rep["fit_min"],
                               (4.0 * (big - 1)) / big, places=9)

    def test_layout1_boundary_count_exact(self):
        # 2^53 is the largest allowed integer count and must parse exactly
        big = 2 ** 53
        recs = [(0.0, 3.0, big), (1.0, 9.0, big)]
        p = self.dir / "bound.bin"
        write_bin(p, recs, 1)
        rep = audit_file(p)
        self.assertEqual(rep["blocks"], 2)
        self.assertEqual(rep["fit_min"], 3.0)
        self.assertEqual(rep["fit_max"], 9.0)
        # and the same data with fractional weights must match
        p0 = self.dir / "bound0.bin"
        write_bin(p0, [(x, y, float(w)) for x, y, w in recs], 0)
        self.assertEqual(stats(audit_file(p0)), stats(rep))

    def test_truncated_and_extra_bytes_rejected(self):
        recs = [(1.0, 2.0, 1.0), (2.0, 3.0, 1.0)]
        p = self.dir / "x.bin"
        write_bin(p, recs)
        blob = p.read_bytes()
        (self.dir / "trunc.bin").write_bytes(blob[:-1])
        (self.dir / "shortrec.bin").write_bytes(blob[:-24])
        (self.dir / "extra.bin").write_bytes(blob + b"\x00")
        (self.dir / "badmagic.bin").write_bytes(b"NOPE01\0\0" + blob[8:])
        # bad layout number
        badlayout = struct.pack("<8sQQ", MAGIC, 1, 7) + struct.pack("<ddd", 1, 2, 1)
        (self.dir / "badlayout.bin").write_bytes(badlayout)
        for name in ("trunc.bin", "shortrec.bin", "extra.bin",
                     "badmagic.bin", "badlayout.bin"):
            with self.assertRaises(ValueError):
                audit_file(self.dir / name)

    def test_missing_file_is_oserror(self):
        with self.assertRaises(OSError):
            audit_file(self.dir / "nope.bin")

    def test_n_zero_rejected(self):
        p = self.dir / "empty.bin"
        write_bin(p, [])
        with self.assertRaises(ValueError):
            audit_file(p)


class Validation(unittest.TestCase):
    def test_nonfinite_and_negative_weight(self):
        bad = [
            [1.0, float("nan"), 1.0],
            [1.0, float("inf"), 1.0],
            [float("-inf"), 1.0, 1.0],
            [1.0, 1.0, -1.0],
            [1.0, 1.0, float("nan")],
        ]
        for row in bad:
            with self.assertRaises(ValueError):
                audit(row)
        # also when delivered through a prebuilt double array
        from array import array
        with self.assertRaises(ValueError):
            audit(array("d", [1.0, float("nan"), 1.0]))
        with self.assertRaises(ValueError):
            audit(array("d", [1.0, 2.0, float("inf")]))

    def test_generator_layout_validation(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                generate(Path(td) / "x.bin", 10, layout=2)

    def test_all_zero_weights(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 0.0, 3.0, 4.0, 0.0])

    def test_empty_and_bad_length(self):
        with self.assertRaises(ValueError):
            audit([])
        with self.assertRaises(ValueError):
            audit([1.0, 2.0])

    def test_type_rejection(self):
        with self.assertRaises(ValueError):
            audit([1, 2, True])
        with self.assertRaises(ValueError):
            audit([1, 2, "1.0"])
        with self.assertRaises(ValueError):
            audit("abc")
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 1.0], shard_rows=0)
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 1.0], shard_rows=True)
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 1.0], shard_rows=1.5)

    def test_layout1_overflow_count_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "o.bin"
            blob = struct.pack("<8sQQ", MAGIC, 1, 1)
            blob += struct.pack("<ddQ", 1.0, 2.0, 2 ** 53 + 1)
            p.write_bytes(blob)
            with self.assertRaises(ValueError):
                audit_file(p)


class ScaleAndPerf(unittest.TestCase):
    def test_large_run_invariants(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "big.bin"
            generate(p, 60000)
            rep = audit_file(p)
            self.assertEqual(rep["n"], 60000)
            self.assertEqual(rep["positive"], 60000)
            self.assertGreaterEqual(rep["blocks"], 1)
            self.assertTrue(math.isfinite(rep["rmse"]))
            self.assertTrue(0.0 <= rep["r2"] <= 1.0)
            self.assertLessEqual(rep["fit_min"], rep["fit_max"])
            # shard changes must not perturb output
            rep2 = audit_file(p, shard_rows=1)
            self.assertEqual(stats(rep), stats(rep2))


if __name__ == "__main__":
    unittest.main()
