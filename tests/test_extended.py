import math
import os
import random
import struct
import tempfile
import unittest
from array import array
from pathlib import Path

from expreg import audit, audit_file

EPS = 2.220446049250313e-16


def asym_loss(pts, a, b, tau):
    total = 0.0
    for x, y, w in pts:
        r = y - (a * x + b)
        total += w * ((1.0 - tau) if r < 0 else tau) * r * r
    return total


def expectile_1d(vals, weights, tau):
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    wall = sum(weights)
    sall = sum(v * w for v, w in zip(vals, weights))
    wlo = slo = 0.0
    k = 0
    m = len(vals)
    while k < m:
        zk = vals[order[k]]
        wk = sk = 0.0
        j = k
        while j < m and vals[order[j]] == zk:
            idx = order[j]
            wk += weights[idx]
            sk += weights[idx] * zk
            j += 1
        whi = wall - wlo
        shi = sall - slo
        e_up = ((1 - tau) * slo + tau * shi) / ((1 - tau) * wlo + tau * whi)
        e_dn = ((1 - tau) * (slo + sk) + tau * (shi - sk)) / (
            (1 - tau) * (wlo + wk) + tau * (whi - wk))
        if e_up >= zk and e_dn <= zk:
            return zk
        if e_up > zk and (j == m or e_dn < vals[order[j]]):
            return e_dn
        wlo += wk
        slo += sk
        k = j
    return vals[order[-1]]


def make_rows(n=80, seed=157):
    random.seed(seed)
    rows = []
    for _ in range(n):
        x = random.uniform(-5, 5)
        u = random.random()
        y = 1.3 * x - 0.7 + (u ** 3 - 0.25) * (1.0 + 0.2 * abs(x))
        w = random.uniform(0.1, 4.0)
        rows.extend((x, y, w))
    return rows


class ExtendedExpReg(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()

    def _tmp(self, name):
        return os.path.join(self.tmp, name)

    def test_global_optimum_against_profile(self):
        for tau in (0.1, 0.5, 0.9, 0.97):
            flat = make_rows()
            rep = audit(flat, tau=tau)
            pts = [tuple(flat[i:i + 3]) for i in range(0, len(flat), 3)]
            got = asym_loss(pts, rep["slope"], rep["intercept"], tau)
            # profile over a dense slope grid using the exact 1D expectile
            best = float("inf")
            for k in range(401):
                a = rep["slope"] * (0.5 + k / 400.0)
                z = [y - a * x for x, y, _ in pts]
                ws = [w for _, _, w in pts]
                b = expectile_1d(z, ws, tau)
                best = min(best, asym_loss(pts, a, b, tau))
            self.assertLessEqual(got, best * (1 + 1e-10) + 1e-14)

    def test_tau_half_is_weighted_least_squares(self):
        flat = make_rows()
        rep = audit(flat, tau=0.5)
        pts = [tuple(flat[i:i + 3]) for i in range(0, len(flat), 3)]
        w = sum(p[2] for p in pts)
        sx = sum(p[2] * p[0] for p in pts)
        sy = sum(p[2] * p[1] for p in pts)
        sxx = sum(p[2] * p[0] * p[0] for p in pts)
        sxy = sum(p[2] * p[0] * p[1] for p in pts)
        a = (w * sxy - sx * sy) / (w * sxx - sx * sx)
        b = (sy - a * sx) / w
        self.assertAlmostEqual(rep["slope"], a, places=10)
        self.assertAlmostEqual(rep["intercept"], b, places=10)

    def test_y_shift_invariant(self):
        flat = make_rows()
        base = audit(flat)
        for c in (1e10, 2.0 ** 48, -1e9):
            shifted = []
            for i in range(0, len(flat), 3):
                shifted.extend((flat[i], flat[i + 1] + c, flat[i + 2]))
            rep = audit(shifted)
            floor = 16 * EPS * abs(c) / 5.0 + 1e-11
            for key in ("slope", "expectile_loss", "pseudo_r2",
                        "upper_weight_share"):
                scale = max(1.0, abs(base[key]), abs(rep[key]))
                self.assertLessEqual(abs(rep[key] - base[key]),
                                     floor * scale + 1e-10, (c, key))
            self.assertLessEqual(
                abs(rep["intercept"] - (base["intercept"] + c)),
                max(1e-7, abs(c) * 1e-12))

    def test_x_shift_invariant(self):
        flat = make_rows()
        base = audit(flat)
        for d in (1e10, -5e9):
            shifted = []
            for i in range(0, len(flat), 3):
                shifted.extend((flat[i] + d, flat[i + 1], flat[i + 2]))
            rep = audit(shifted)
            floor = 16 * EPS * abs(d) / 5.0 + 1e-11
            for key in ("slope", "expectile_loss", "pseudo_r2",
                        "upper_weight_share"):
                scale = max(1.0, abs(base[key]), abs(rep[key]))
                self.assertLessEqual(abs(rep[key] - base[key]),
                                     floor * scale + 1e-10, (d, key))
            target = base["intercept"] - base["slope"] * d
            tol = floor * abs(d) + 16 * EPS * abs(base["slope"] * d) + 1e-7
            self.assertLessEqual(abs(rep["intercept"] - target), tol)

    def test_extreme_scales(self):
        flat = make_rows()
        base = audit(flat)
        for s in (1e160, 1e-180, 1e300):
            scaled = []
            for i in range(0, len(flat), 3):
                scaled.extend((flat[i], flat[i + 1] * s, flat[i + 2]))
            rep = audit(scaled)
            self.assertTrue(math.isfinite(rep["slope"]))
            self.assertAlmostEqual(rep["slope"] / base["slope"], s, places=8)
            self.assertAlmostEqual(rep["pseudo_r2"], base["pseudo_r2"],
                                   places=8)

    def test_weight_scale_invariant(self):
        flat = make_rows()
        base = audit(flat)
        for ws in (1e300, 1e-300):
            scaled = []
            for i in range(0, len(flat), 3):
                scaled.extend((flat[i], flat[i + 1], flat[i + 2] * ws))
            rep = audit(scaled)
            for key in ("slope", "intercept", "expectile_loss",
                        "pseudo_r2", "upper_weight_share"):
                self.assertAlmostEqual(rep[key], base[key], places=8,
                                       msg=(ws, key))

    def test_permutation_and_split(self):
        flat = make_rows()
        base = audit(flat)
        pts = [tuple(flat[i:i + 3]) for i in range(0, len(flat), 3)]
        random.shuffle(pts)
        shuffled = audit([v for p in pts for v in p])
        # summation order changes, so allow a 1-ULP-level tolerance
        for key in ("slope", "intercept", "expectile_loss"):
            self.assertAlmostEqual(shuffled[key], base[key], places=12)
        split = []
        for x, y, w in pts:
            split.extend((x, y, w / 2.0))
            split.extend((x, y, w - w / 2.0))
        rs = audit(split)
        for key in ("slope", "intercept", "expectile_loss"):
            self.assertAlmostEqual(rs[key], base[key], places=10)

    def test_zero_weight_outliers_ignored(self):
        flat = make_rows()
        base = audit(flat)
        withz = list(flat) + [1e300, -1e300, 0.0, -1e300, 1e300, 0.0]
        rep = audit(withz)
        self.assertEqual(rep["positive"], base["positive"])
        self.assertEqual(rep["n"], base["n"] + 2)
        for key in ("slope", "intercept", "expectile_loss"):
            self.assertEqual(rep[key], base[key])

    def test_constant_y(self):
        rep = audit([1.0, 5.0, 1.0, 2.0, 5.0, 1.0, 3.0, 5.0, 2.0])
        self.assertIsNone(rep["pseudo_r2"])
        self.assertEqual(rep["slope"], 0.0)
        self.assertEqual(rep["expectile_loss"], 0.0)

    def test_invalid_inputs(self):
        good = [1.0, 3.0, 1.0, 2.0, 5.0, 1.0, 3.0, 7.0, 1.0]
        for tau in (0.0, 1.0, -0.1, 1.1, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                audit(good, tau=tau)
        for shard in (0, -1, 1.5, True, "7"):
            with self.assertRaises(ValueError):
                audit(good, shard_rows=shard)
        # huge shard accepted
        self.assertTrue(audit(good, shard_rows=2 ** 80)["ok"])
        with self.assertRaises(ValueError):
            audit([float("nan"), 1.0, 1.0, 2.0, 2.0, 1.0, 3.0, 3.0, 1.0])
        with self.assertRaises(ValueError):
            audit([1.0, 1.0, -1.0, 2.0, 2.0, 1.0, 3.0, 3.0, 1.0])
        with self.assertRaises(ValueError):  # constant x
            audit([2.0, 1.0, 1.0, 2.0, 4.0, 1.0, 2.0, 9.0, 1.0])
        with self.assertRaises(ValueError):  # one positive row
            audit([1.0, 1.0, 1.0, 2.0, 2.0, 0.0])
        with self.assertRaises(ValueError):  # bad length
            audit([1.0, 2.0])
        with self.assertRaises(ValueError):  # bool element
            audit([True, 1.0, 1.0, 2.0, 2.0, 1.0, 3.0, 3.0, 1.0])

    def test_file_layouts_and_shards(self):
        n = 1000
        random.seed(9)
        rec0, rec1 = bytearray(), bytearray()
        for _ in range(n):
            x = random.uniform(-4, 4)
            y = 0.6 * x + random.random()
            c = 1 + random.randrange(20)
            rec0 += struct.pack("<ddd", x, y, c / 4.0)
            rec1 += struct.pack("<ddQ", x, y, c)
        p0 = self._tmp("l0.bin")
        p1 = self._tmp("l1.bin")
        Path(p0).write_bytes(struct.pack("<8sQQ", b"EXPR01\0\0", n, 0) + bytes(rec0))
        Path(p1).write_bytes(struct.pack("<8sQQ", b"EXPR01\0\0", n, 1) + bytes(rec1))
        r0 = audit_file(p0)
        r1 = audit_file(p1, shard_rows=17)
        for key in ("slope", "intercept", "expectile_loss", "pseudo_r2",
                    "upper_weight_share"):
            self.assertAlmostEqual(r0[key], r1[key], places=8)
        # shard invariance is bit-exact (same packed data, same order)
        r_single = audit_file(p0, shard_rows=1)
        r_huge = audit_file(p0, shard_rows=2 ** 80)
        for key in ("slope", "intercept", "expectile_loss"):
            self.assertEqual(r_single[key], r_huge[key])

    def test_file_rejection(self):
        good = struct.pack("<ddd", 1.0, 2.0, 1.0) * 3
        p = self._tmp("magic.bin")
        Path(p).write_bytes(struct.pack("<8sQQ", b"WRONG!!\x00", 3, 0) + good)
        with self.assertRaises(ValueError):
            audit_file(p)
        p = self._tmp("trunc.bin")
        Path(p).write_bytes(struct.pack("<8sQQ", b"EXPR01\0\0", 3, 0) + good[:-4])
        with self.assertRaises(ValueError):
            audit_file(p)
        with self.assertRaises(OSError):
            audit_file(self._tmp("missing.bin"))

    def test_subnormal_scale(self):
        tiny = 5e-324
        rep = audit([tiny, 2 * tiny, 1.0, 2 * tiny, 4 * tiny, 1.0,
                     3 * tiny, 3 * tiny, 2.0])
        for key in ("slope", "intercept", "expectile_loss"):
            self.assertTrue(math.isfinite(rep[key]), key)


if __name__ == "__main__":
    unittest.main()

