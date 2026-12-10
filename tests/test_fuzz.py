import itertools
import math
import random
import unittest

from rankcorr import audit


def reference(rows):
    pts = {}
    for x, y, w in rows:
        if w <= 0:
            continue
        key = (x + 0.0, y + 0.0)
        pts[key] = pts.get(key, 0.0) + w
    keys = list(pts)
    W = sum(pts.values())
    p = {k: pts[k] / W for k in keys}

    def marginal(idx):
        m = {}
        for k, pv in p.items():
            m[k[idx]] = m.get(k[idx], 0.0) + pv
        vals = sorted(m)
        cum, rank, tc = 0.0, {}, 0.0
        for v in vals:
            a = m[v]
            rank[v] = cum + 0.5 * a
            tc += a * (1.0 - a) * (1.0 + a)
            cum += a
        return rank, tc

    rx, tcx = marginal(0)
    ry, tcy = marginal(1)
    cov = sum(p[k] * (rx[k[0]] - 0.5) * (ry[k[1]] - 0.5) for k in keys)
    rho = None if tcx == 0 or tcy == 0 else 12.0 * cov / math.sqrt(tcx * tcy)

    P = Q = 0.0
    ax = {}
    for k, pv in p.items():
        ax[k[0]] = ax.get(k[0], 0.0) + pv
    dx = 0.5 * sum(a * (1.0 - a) for a in ax.values())
    for i, j in itertools.combinations(keys, 2):
        d = (i[0] - j[0]) * (i[1] - j[1])
        if d > 0:
            P += p[i] * p[j]
        elif d < 0:
            Q += p[i] * p[j]
    sd = None if dx == 0 else (P - Q) / dx
    return W, tcx, tcy, rho, sd


class FuzzAgainstReference(unittest.TestCase):
    def test_random_datasets(self):
        rng = random.Random(20261211)
        scales = (1.0, 1e120, 1e-120, 1e-300)
        for trial in range(120):
            n = rng.randint(1, 26)
            xvals = [float(rng.randint(-3, 3)) for _ in range(n)]
            yvals = [float(rng.randint(-3, 3)) for _ in range(n)]
            scale = scales[trial % len(scales)]
            weights = [rng.choice((0.0, 0.0, 0.25, 1.0, 2.5, 7.0)) * scale
                       for _ in range(n)]
            rows = list(zip(xvals, yvals, weights))
            if all(w == 0.0 for _, _, w in rows):
                continue
            got = audit([v for r in rows for v in r])
            W, tcx, tcy, rho, sd = reference(rows)
            self.assertTrue(math.isfinite(got["effective_weight"]))
            rel = abs(got["effective_weight"] - W) / W
            self.assertLess(rel, 1e-10, "effective_weight relative drift")
            self.assertAlmostEqual(got["tie_correction_x"], tcx, places=10)
            self.assertAlmostEqual(got["tie_correction_y"], tcy, places=10)
            if rho is None:
                self.assertIsNone(got["rho"])
            else:
                self.assertAlmostEqual(got["rho"], max(-1, min(1, rho)), places=10)
            if sd is None:
                self.assertIsNone(got["somers_d"])
            else:
                self.assertAlmostEqual(got["somers_d"], max(-1, min(1, sd)), places=10)
            self.assertTrue(-1.0 <= got["tie_correction_x"] < 1.0)
            self.assertTrue(-1.0 <= got["tie_correction_y"] < 1.0)

    def test_split_invariance_fuzz(self):
        rng = random.Random(777)
        for _ in range(40):
            base = [(float(rng.randint(0, 5)), float(rng.randint(0, 5)),
                     rng.uniform(0.1, 5.0)) for _ in range(rng.randint(2, 12))]
            ref = audit([v for r in base for v in r])
            split = []
            for x, y, w in base:
                k = rng.randint(1, 4)
                cuts = sorted(rng.random() for _ in range(k - 1))
                prev = 0.0
                for c in cuts:
                    split.append((x, y, w * (c - prev)))
                    prev = c
                split.append((x, y, w * (1.0 - prev)))
            rng.shuffle(split)
            got = audit([v for r in split for v in r])
            self.assertEqual(got["unique_pairs"], ref["unique_pairs"])
            self.assertAlmostEqual(got["effective_weight"], ref["effective_weight"], places=9)
            self.assertAlmostEqual(got["rho"], ref["rho"], places=11)
            self.assertAlmostEqual(got["somers_d"], ref["somers_d"], places=11)
            self.assertAlmostEqual(got["tie_correction_x"], ref["tie_correction_x"], places=11)
            self.assertAlmostEqual(got["tie_correction_y"], ref["tie_correction_y"], places=11)

