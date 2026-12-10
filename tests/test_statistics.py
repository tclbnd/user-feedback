import math
import os
import random
import struct
import tempfile
import unittest

from rankcorr import audit, audit_file, generate

TMP = "/private/tmp/zq-single-pilot-oo26mm52/N188/tmp"
os.makedirs(TMP, exist_ok=True)


def write_bin(rows, layout=0, n=None, tail=b"", magic=b"RKCR01\0\0", bad_size=None):
    fd, path = tempfile.mkstemp(dir=TMP, suffix=".bin")
    with os.fdopen(fd, "wb") as f:
        nrows = len(rows) if n is None else n
        f.write(struct.pack("<8sQQ", magic, nrows, layout))
        for row in rows:
            if layout == 0:
                f.write(struct.pack("<ddd", row[0], row[1], row[2]))
            else:
                f.write(struct.pack("<ddQ", row[0], row[1], int(row[2])))
        if tail:
            f.write(tail)
        if bad_size is not None:
            f.truncate(bad_size)
    return path


class ExactKnownCases(unittest.TestCase):
    def test_readme_example(self):
        rep = audit([0, 0, 1, 0, 1, 1, 1, 1, 1])
        self.assertEqual(rep["unique_pairs"], 3)
        self.assertEqual(rep["effective_weight"], 3.0)
        # a = (2/3, 1/3): 1 - ((2/3)^3 + (1/3)^3) = 2/3
        self.assertAlmostEqual(rep["tie_correction_x"], 2.0 / 3.0, places=15)
        self.assertAlmostEqual(rep["tie_correction_y"], 2.0 / 3.0, places=15)
        self.assertAlmostEqual(rep["rho"], 0.5, places=15)
        self.assertAlmostEqual(rep["somers_d"], 0.5, places=15)

    def test_strict_monotone_equal_weight(self):
        rep = audit([1, 10, 1, 2, 20, 1, 3, 30, 1, 4, 40, 1])
        self.assertEqual((rep["n"], rep["positive"], rep["unique_pairs"]), (4, 4, 4))
        self.assertEqual(rep["effective_weight"], 4.0)
        self.assertEqual(rep["rho"], 1.0)
        self.assertEqual(rep["somers_d"], 1.0)
        # four equal, distinct values: 1 - 4*(1/4)^3 = 15/16
        self.assertAlmostEqual(rep["tie_correction_x"], 15.0 / 16.0, places=15)
        self.assertAlmostEqual(rep["tie_correction_y"], 15.0 / 16.0, places=15)

    def test_strict_reverse(self):
        rep = audit([1, 40, 1, 2, 30, 1, 3, 20, 1, 4, 10, 1])
        self.assertEqual(rep["rho"], -1.0)
        self.assertEqual(rep["somers_d"], -1.0)

    def test_signed_zero_merge(self):
        # three rows collapse onto (0,0); one distinct point (1,1)
        rep = audit([-0.0, 0.0, 1.0, 0.0, -0.0, 2.0, 0.0, 0.0, 3.0, 1.0, 1.0, 1.0])
        self.assertEqual(rep["positive"], 4)
        self.assertEqual(rep["unique_pairs"], 2)
        self.assertEqual(rep["effective_weight"], 7.0)
        # both x and y vary over the two merged points, so rho/somers exist
        self.assertAlmostEqual(rep["rho"], 1.0, places=14)
        self.assertAlmostEqual(rep["somers_d"], 1.0, places=14)
        self.assertEqual(rep["tie_correction_x"], rep["tie_correction_y"])
        self.assertGreater(rep["tie_correction_x"], 0.0)

    def test_signed_zero_x_constant(self):
        # all distinct points share x=0 (signed zeros merged): rho/somers null
        rep = audit([-0.0, 0.0, 1.0, 0.0, -0.0, 2.0, 0.0, 1.0, 3.0])
        self.assertEqual(rep["unique_pairs"], 2)
        self.assertIsNone(rep["rho"])
        self.assertIsNone(rep["somers_d"])
        self.assertEqual(rep["tie_correction_x"], 0.0)
        self.assertGreater(rep["tie_correction_y"], 0.0)


class TiesAndDegeneracy(unittest.TestCase):
    def test_x_constant(self):
        rep = audit([5, 1, 1, 5, 2, 1, 5, 3, 2])
        self.assertIsNone(rep["rho"])
        self.assertIsNone(rep["somers_d"])
        self.assertEqual(rep["tie_correction_x"], 0.0)
        # y masses (1/4, 1/4, 1/2): 1 - (1/64 + 1/64 + 1/8) = 31/32 ... recompute
        b = (0.25, 0.25, 0.5)
        self.assertAlmostEqual(rep["tie_correction_y"],
                               1.0 - sum(v ** 3 for v in b), places=15)

    def test_y_constant_x_varies(self):
        rep = audit([1, 7, 1, 2, 7, 1, 3, 7, 2])
        self.assertIsNone(rep["rho"])
        self.assertEqual(rep["somers_d"], 0.0)
        self.assertEqual(rep["tie_correction_y"], 0.0)
        self.assertGreater(rep["tie_correction_x"], 0.0)

    def test_both_constant(self):
        rep = audit([2, 2, 1, 2, 2, 3])
        self.assertEqual(rep["unique_pairs"], 1)
        self.assertIsNone(rep["rho"])
        self.assertIsNone(rep["somers_d"])
        self.assertEqual(rep["tie_correction_x"], 0.0)
        self.assertEqual(rep["tie_correction_y"], 0.0)

    def test_single_positive_record(self):
        rep = audit([9, 9, 2.5, 9, 9, 0.0, 1e308, -1e308, 0.0])
        self.assertEqual((rep["n"], rep["positive"], rep["unique_pairs"]), (3, 1, 1))
        self.assertEqual(rep["effective_weight"], 2.5)
        self.assertIsNone(rep["rho"])
        self.assertIsNone(rep["somers_d"])
        self.assertEqual(rep["tie_correction_x"], 0.0)
        self.assertEqual(rep["tie_correction_y"], 0.0)

    def test_both_sided_ties_against_bruteforce(self):
        rows = [
            (0, 0, 1.0), (0, 1, 2.0), (1, 0, 0.5),
            (1, 1, 1.5), (2, 2, 3.0), (2, 0, 0.25),
        ]
        rep = audit([v for r in rows for v in r])
        W = sum(r[2] for r in rows)
        pts = {(r[0], r[1]): 0.0 for r in rows}
        for r in rows:
            pts[(r[0], r[1])] += r[2]
        P = Q = 0.0
        keys = list(pts)
        # unordered point pairs i < j; both numerator and denominator use
        # the same one-direction convention, matching (P_w - Q_w) / D_x
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                dx = keys[i][0] - keys[j][0]
                dy = keys[i][1] - keys[j][1]
                ww = pts[keys[i]] * pts[keys[j]]
                if dx * dy > 0:
                    P += ww
                elif dx * dy < 0:
                    Q += ww
        ax = {}
        for (x, y), w in pts.items():
            ax[x] = ax.get(x, 0.0) + w
        # one-direction tie-free mass: sum over x-groups a_k (W - a_k) / 2,
        # equivalently (W^2 - sum W_k^2) / 2
        denom = 0.5 * (W * W - sum(v * v for v in ax.values()))
        expect_sd = (P - Q) / denom
        self.assertAlmostEqual(rep["somers_d"], expect_sd, places=13)
        self.assertTrue(-1.0 <= rep["somers_d"] <= 1.0)
        self.assertTrue(-1.0 <= rep["rho"] <= 1.0)


def brute_force(rows):
    """Reference implementation using merged unique points and masses."""
    pts = {}
    for x, y, w in rows:
        if w <= 0:
            continue
        key = (x + 0.0, y + 0.0)
        pts[key] = pts.get(key, 0.0) + w
    keys = list(pts)
    W = sum(pts.values())
    p = {k: pts[k] / W for k in keys}

    def marginals(idx):
        m = {}
        for k, pv in p.items():
            m[k[idx]] = m.get(k[idx], 0.0) + pv
        vals = sorted(m)
        cum = 0.0
        rank = {}
        tc = 0.0
        for v in vals:
            a = m[v]
            rank[v] = cum + 0.5 * a
            tc += a * (1.0 - a) * (1.0 + a)  # 1 - sum a^3
            cum += a
        return rank, tc

    rx, tcx = marginals(0)
    ry, tcy = marginals(1)
    cov = sum(p[k] * (rx[k[0]] - 0.5) * (ry[k[1]] - 0.5) for k in keys)
    rho = None if tcx == 0 or tcy == 0 else 12.0 * cov / math.sqrt(tcx * tcy)

    P = Q = 0.0
    ax = {}
    for k, pv in p.items():
        ax[k[0]] = ax.get(k[0], 0.0) + pv
    dx = 0.5 * sum(a * (1.0 - a) for a in ax.values())  # unordered tie-free mass
    for ii in range(len(keys)):
        for jj in range(ii + 1, len(keys)):
            i, j = keys[ii], keys[jj]
            d = (i[0] - j[0]) * (i[1] - j[1])
            if d > 0:
                P += p[i] * p[j]
            elif d < 0:
                Q += p[i] * p[j]
    sd = None if dx == 0 else (P - Q) / dx
    return {
        "unique_pairs": len(keys),
        "effective_weight": W,
        "rho": rho,
        "somers_d": sd,
        "tie_correction_x": tcx,
        "tie_correction_y": tcy,
    }


class InvarianceAndStability(unittest.TestCase):
    BASE = [
        (-2.0, 3.0, 1.5), (-2.0, -1.0, 0.5), (0.0, 0.0, 2.0),
        (0.0, 0.0, 1.0), (1.5, 4.0, 3.0), (1.5, -2.0, 0.25),
        (4.0, 5.0, 2.25), (4.0, 5.0, 0.75), (7.0, -7.0, 1.0),
    ]

    def _base_rep(self, **kw):
        return audit([v for r in self.BASE for v in r], **kw)

    def test_bruteforce_crosscheck(self):
        got = self._base_rep()
        exp = brute_force(self.BASE)
        self.assertEqual(got["unique_pairs"], exp["unique_pairs"])
        self.assertAlmostEqual(got["effective_weight"], exp["effective_weight"], places=12)
        self.assertAlmostEqual(got["rho"], exp["rho"], places=12)
        self.assertAlmostEqual(got["somers_d"], exp["somers_d"], places=12)
        self.assertAlmostEqual(got["tie_correction_x"], exp["tie_correction_x"], places=12)
        self.assertAlmostEqual(got["tie_correction_y"], exp["tie_correction_y"], places=12)

    def test_atom_split_and_shuffle(self):
        ref = self._base_rep()
        rng = random.Random(42)
        split = []
        zero_rows = 0
        for x, y, w in self.BASE:
            # split every atom into a big piece and several tiny fragments
            pieces = [w * 0.7]
            rest = w * 0.3
            for _ in range(rng.randint(1, 4)):
                frag = rest * rng.random()
                pieces.append(frag)
                rest -= frag
            pieces.append(rest)
            for pc in pieces:
                split.append((x, y, pc))
            if rng.random() < 0.5:
                split.append((x, y, 0.0))  # zero-weight noise rows
                zero_rows += 1
        rng.shuffle(split)
        got = audit([v for r in split for v in r])
        for k in ("unique_pairs", "effective_weight", "rho", "somers_d",
                  "tie_correction_x", "tie_correction_y"):
            self.assertAlmostEqual(got[k], ref[k], places=12, msg=k)
        self.assertEqual(got["positive"], len(split) - zero_rows)

    def test_shard_rows_invariance(self):
        ref = self._base_rep()
        for shard in (1, 2, 3, 7, 17, 4096, 2 ** 80):
            got = self._base_rep(shard_rows=shard)
            for k in ("unique_pairs", "effective_weight", "rho", "somers_d",
                      "tie_correction_x", "tie_correction_y"):
                self.assertAlmostEqual(got[k], ref[k], places=14, msg=(k, shard))

    def test_monotone_transforms_and_extremes(self):
        ref = self._base_rep()
        transforms = [
            (lambda x: x + 1e6, lambda y: y - 5.0),
            (lambda x: x * 3.25, lambda y: y * 1e-12),
            (lambda x: x ** 3, lambda y: y ** 3),
            (lambda x: math.exp(x * 0.05), lambda y: math.exp(y * 0.05)),
            (lambda x: x + 1e15, lambda y: y - 1e15),
        ]
        for fx, fy in transforms:
            rows = [(fx(x), fy(y), w) for x, y, w in self.BASE]
            got = audit([v for r in rows for v in r])
            self.assertEqual(got["unique_pairs"], ref["unique_pairs"])
            self.assertAlmostEqual(got["effective_weight"], ref["effective_weight"], places=10)
            self.assertAlmostEqual(got["rho"], ref["rho"], places=10)
            self.assertAlmostEqual(got["somers_d"], ref["somers_d"], places=10)
            self.assertAlmostEqual(got["tie_correction_x"], ref["tie_correction_x"], places=10)
            self.assertAlmostEqual(got["tie_correction_y"], ref["tie_correction_y"], places=10)

    def test_subnormal_coordinate_ordering(self):
        # distinct subnormal coordinates keep their strict ordering
        ref_rows = [(0.0, 0.0, 1.0), (1.0, 1.0, 1.0),
                    (2.0, 0.0, 1.0), (3.0, 3.0, 1.0)]
        ref = audit([v for r in ref_rows for v in r])
        xs = [0.0, 5e-324, 1e-320, 2e-320]
        sub = [(xs[i], y, w) for i, (x, y, w) in enumerate(ref_rows)]
        got = audit([v for r in sub for v in r])
        self.assertEqual(got["unique_pairs"], ref["unique_pairs"])
        self.assertAlmostEqual(got["rho"], ref["rho"], places=12)
        self.assertAlmostEqual(got["somers_d"], ref["somers_d"], places=12)

    def test_sign_flip_exact(self):
        ref = self._base_rep()
        flipped = [(-x, y, w) for x, y, w in self.BASE]
        got = audit([v for r in flipped for v in r])
        self.assertAlmostEqual(got["rho"], -ref["rho"], places=14)
        self.assertAlmostEqual(got["somers_d"], -ref["somers_d"], places=14)
        flipped2 = [(x, -y, w) for x, y, w in self.BASE]
        got2 = audit([v for r in flipped2 for v in r])
        self.assertAlmostEqual(got2["rho"], -ref["rho"], places=14)
        self.assertAlmostEqual(got2["somers_d"], -ref["somers_d"], places=14)

    def test_extreme_weight_dynamic_range(self):
        rows = [
            (0.0, 0.0, 1e-150), (1.0, 1.0, 1e150),
            (2.0, 0.0, 5e-120), (3.0, 3.0, 2e100),
        ]
        got = audit([v for r in rows for v in r])
        for k in ("rho", "somers_d", "tie_correction_x", "tie_correction_y"):
            self.assertTrue(math.isfinite(got[k]), msg=k)
        self.assertTrue(math.isfinite(got["effective_weight"]))

    def test_all_huge_weights(self):
        rows = [(0.0, 0.0, 1e200), (1.0, 2.0, 3e200), (2.0, 1.0, 2e200)]
        got = audit([v for r in rows for v in r])
        self.assertTrue(math.isfinite(got["effective_weight"]))
        self.assertTrue(math.isfinite(got["rho"]) and math.isfinite(got["somers_d"]))

    def test_all_tiny_subnormal_weights(self):
        rows = [(0.0, 0.0, 1e-320), (1.0, 2.0, 3e-320), (2.0, 1.0, 2e-320)]
        got = audit([v for r in rows for v in r])
        self.assertTrue(got["effective_weight"] > 0.0 and math.isfinite(got["effective_weight"]))
        self.assertTrue(math.isfinite(got["rho"]) and math.isfinite(got["somers_d"]))

    def test_dominant_tie_group(self):
        rows = [(0.0, 0.0, 1e140)] + [
            (float(i), float(i + 3), 1e-100) for i in range(1, 8)
        ]
        got = audit([v for r in rows for v in r])
        for k in ("rho", "somers_d", "tie_correction_x", "tie_correction_y"):
            self.assertTrue(math.isfinite(got[k]), msg=k)
        # dominant group keeps most of the mass but does not collapse to null
        self.assertGreater(got["tie_correction_x"], 0.0)

    def test_layout1_equivalence(self):
        ref = self._base_rep()
        int_rows = [(x, y, max(1, int(round(w * 4)))) for x, y, w in self.BASE]
        p0 = write_bin([(x, y, float(c)) for x, y, c in int_rows], layout=0)
        p1 = write_bin(int_rows, layout=1)
        try:
            g0 = audit_file(p0)
            g1 = audit_file(p1)
            for k in ("unique_pairs", "rho", "somers_d",
                      "tie_correction_x", "tie_correction_y"):
                self.assertAlmostEqual(g0[k], g1[k], places=13, msg=k)
            self.assertAlmostEqual(g0["effective_weight"], ref["effective_weight"] * 4.0, places=8)
        finally:
            os.unlink(p0)
            os.unlink(p1)

    def test_layout1_max_count_accepted(self):
        p = write_bin([(1.0, 1.0, 2 ** 53), (2.0, 2.0, 1.0)], layout=1)
        try:
            got = audit_file(p)
            self.assertEqual(got["unique_pairs"], 2)
            self.assertEqual(got["effective_weight"], float(2 ** 53) + 1.0)
        finally:
            os.unlink(p)

    def test_file_matches_flat_and_gen(self):
        rows = self.BASE + [(1e308, -1e308, 0.0), (-0.0, 0.0, 0.0)]
        p = write_bin(rows)
        try:
            got = audit_file(p)
            ref = audit([v for r in rows for v in r])
            for k in ("n", "positive", "unique_pairs", "effective_weight",
                      "rho", "somers_d", "tie_correction_x", "tie_correction_y"):
                self.assertEqual(got[k], ref[k], msg=k)
        finally:
            os.unlink(p)

