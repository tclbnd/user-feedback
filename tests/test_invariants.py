import json, math, random, struct, subprocess, sys, tempfile, unittest
from array import array
from fractions import Fraction
from pathlib import Path
from kendall import audit, audit_file, generate


def reference(rows):
    """Exact Fraction reference implementing the documented statistical spec."""
    agg = {}
    for x, y, w in rows:
        if w > 0:
            key = (x, y)  # -0.0 == 0.0 and hash-equal in Python
            agg[key] = agg.get(key, Fraction(0)) + Fraction(w)
    pts = [(x, y, w) for (x, y), w in agg.items()]
    if not pts:
        return None
    W = sum(w for _, _, w in pts)
    u = [(x, y, w / W) for x, y, w in pts]
    m = len(u)
    c = d = Fraction(0)
    gx, gy = {}, {}
    for x, y, w in u:
        gx[x] = gx.get(x, Fraction(0)) + w
        gy[y] = gy.get(y, Fraction(0)) + w
    Tx = sum(v * v for v in gx.values())
    Ty = sum(v * v for v in gy.values())
    for i in range(m):
        x1, y1, w1 = u[i]
        for j in range(i + 1, m):
            x2, y2, w2 = u[j]
            if x1 == x2 or y1 == y2:
                continue
            if (x1 < x2) == (y1 < y2):
                c += 2 * w1 * w2
            else:
                d += 2 * w1 * w2
    diff = c - d
    dx, dy = 1 - Tx, 1 - Ty
    return dict(n=len(rows), positive=sum(1 for _, _, w in rows if w > 0), unique_pairs=m,
                tau_b=float(diff) / math.sqrt(float(dx) * float(dy)) if dx and dy else None,
                somers_d=float(diff) / float(dx) if dx else None,
                concordant_share=float(c), discordant_share=float(d))


def flat(rows):
    return [v for r in rows for v in r]


class Check:
    @staticmethod
    def close(test, got, exp, places=11):
        for k in ("tau_b", "somers_d", "concordant_share", "discordant_share"):
            if exp[k] is None:
                test.assertIsNone(got[k], k)
            else:
                test.assertAlmostEqual(got[k], exp[k], places=places, msg=k)
        test.assertEqual(got["unique_pairs"], exp["unique_pairs"])
        test.assertEqual(got["positive"], exp["positive"])
        test.assertEqual(got["n"], exp["n"])

    @staticmethod
    def same(test, rows_a, rows_b, places=11):
        a, b = audit(flat(rows_a)), audit(flat(rows_b))
        for k in ("tau_b", "somers_d", "concordant_share", "discordant_share"):
            if a[k] is None:
                test.assertIsNone(b[k], k)
            else:
                test.assertAlmostEqual(a[k], b[k], places=places, msg=k)
        test.assertEqual(a["unique_pairs"], b["unique_pairs"])


class ReferenceConformance(unittest.TestCase):
    def test_random_against_reference(self):
        rng = random.Random(42)
        for _ in range(30):
            rows = []
            for _ in range(rng.randrange(1, 40)):
                x = rng.choice([0.0, 1.0, 2.0, 3.0, -1.5, 7.25])
                y = rng.choice([0.0, 1.0, 2.0, -0.5, 3.5])
                w = rng.choice([0.0, 0.5, 1.0, 2.0, 3.0, 17.0])
                rows.append((x, y, w))
            exp = reference(rows)
            if exp is None:
                with self.assertRaises(ValueError):
                    audit(flat(rows))
                continue
            got = audit(flat(rows), shard_rows=rng.choice([1, 2, 7, 4096]))
            self.assertTrue(got["ok"])
            Check.close(self, got, exp)

    def test_weighted_ties(self):
        rows = [(1.0, 1.0, 2.0), (1.0, 2.0, 1.0), (2.0, 1.0, 3.0),
                (2.0, 2.0, 1.0), (3.0, 1.0, 2.0), (3.0, 3.0, 5.0)]
        Check.close(self, audit(flat(rows)), reference(rows))

    def test_duplicate_points_merge(self):
        rows = [(1.0, 2.0, 1.0), (1.0, 2.0, 2.0), (2.0, 1.0, 1.0),
                (2.0, 1.0, 1.0), (3.0, 3.0, 4.0)]
        got = audit(flat(rows))
        self.assertEqual(got["unique_pairs"], 3)
        Check.close(self, got, reference(rows))

    def test_negative_zero_coordinate(self):
        rows = [(-0.0, 1.0, 1.0), (0.0, 1.0, 1.0), (1.0, 2.0, 1.0)]
        got = audit(flat(rows))
        self.assertEqual(got["unique_pairs"], 2)
        Check.close(self, got, reference(rows))


class Invariance(unittest.TestCase):
    BASE = [(1.0, 2.0, 1.0), (2.0, 1.0, 2.0), (3.0, 5.0, 3.0), (4.0, 4.0, 1.0),
            (5.0, 7.0, 2.0), (2.0, 3.0, 1.0), (3.0, 5.0, 1.0), (6.0, 1.0, 4.0)]

    def test_permutation(self):
        rng = random.Random(7)
        rows = self.BASE * 3
        rng.shuffle(rows)
        Check.same(self, self.BASE, rows)

    def test_split_merge(self):
        rng = random.Random(3)
        split = []
        for x, y, w in self.BASE:
            k = rng.randrange(1, 5)
            for _ in range(k):
                split.append((x, y, w / k))
        rng.shuffle(split)
        Check.same(self, self.BASE, split)

    def test_monotone_transforms(self):
        for f in (lambda v: v + 1e12, lambda v: v * 1e160, lambda v: v * 1e-180,
                  lambda v: v ** 3, lambda v: math.exp(v / 3.0)):
            Check.same(self, self.BASE, [(f(x), y, w) for x, y, w in self.BASE])
            Check.same(self, self.BASE, [(x, f(y), w) for x, y, w in self.BASE])

    def test_weight_scaling(self):
        for s in (1e306, 1e307, 4e307, 1e-300, 3.0, 0.125):
            Check.same(self, self.BASE, [(x, y, w * s) for x, y, w in self.BASE])
        # subnormal weights carry reduced input precision
        Check.same(self, self.BASE, [(x, y, w * 1e-320) for x, y, w in self.BASE], places=2)

    def test_zero_weight_outliers(self):
        rows = self.BASE + [(1e200, -1e200, 0.0), (-1e200, 1e200, 0.0), (0.0, 0.0, 0.0)]
        got = audit(flat(rows))
        self.assertEqual(got["n"], len(self.BASE) + 3)
        self.assertEqual(got["positive"], len(self.BASE))
        base = audit(flat(self.BASE))
        for k in ("tau_b", "somers_d", "concordant_share", "discordant_share", "unique_pairs"):
            self.assertEqual(got[k], base[k], k)

    def test_shard_rows_invariance(self):
        rows = self.BASE * 5
        want = audit(flat(rows), shard_rows=1)
        for sr in (2, 17, 4096, 2 ** 80):
            self.assertEqual(audit(flat(rows), shard_rows=sr), want)

    def test_concentrated_ties(self):
        rows = [(1.0, 1.0, 1e12)] + [(float(i), float(i % 3), 1.0) for i in range(2, 12)]
        got = audit(flat(rows))
        self.assertTrue(all(math.isfinite(got[k]) for k in
                            ("tau_b", "somers_d", "concordant_share", "discordant_share")))
        Check.close(self, got, reference(rows), places=9)


class Degenerate(unittest.TestCase):
    def test_constant_x(self):
        got = audit([1.0, 1.0, 1.0, 1.0, 2.0, 1.0, 1.0, 3.0, 2.0])
        self.assertIsNone(got["tau_b"])
        self.assertIsNone(got["somers_d"])

    def test_constant_y(self):
        got = audit([1.0, 5.0, 1.0, 2.0, 5.0, 1.0, 3.0, 5.0, 2.0])
        self.assertIsNone(got["tau_b"])
        self.assertEqual(got["somers_d"], 0.0)

    def test_single_point(self):
        got = audit([1.0, 2.0, 3.0])
        self.assertIsNone(got["tau_b"])
        self.assertIsNone(got["somers_d"])
        self.assertEqual(got["unique_pairs"], 1)

    def test_all_zero_weight(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 0.0, 3.0, 4.0, 0.0])


class Validation(unittest.TestCase):
    def test_nonfinite(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                audit([1.0, 2.0, 1.0, bad, 2.0, 1.0])
            with self.assertRaises(ValueError):
                audit([1.0, 2.0, 1.0, 2.0, bad, 1.0])
            with self.assertRaises(ValueError):
                audit([1.0, 2.0, 1.0, 2.0, 3.0, bad])
            # non-finite value inside a zero-weight row is still rejected
            with self.assertRaises(ValueError):
                audit([1.0, 2.0, 1.0, bad, 3.0, 0.0])

    def test_negative_weight(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, -1.0, 2.0, 3.0, 1.0])

    def test_types(self):
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, True, 2.0, 3.0, 1.0])
        with self.assertRaises(ValueError):
            audit("1.0,2.0,1.0")
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, "1", 2.0, 3.0, 1.0])
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, None, 2.0, 3.0, 1.0])

    def test_shape_and_empty(self):
        with self.assertRaises(ValueError):
            audit([])
        with self.assertRaises(ValueError):
            audit([1.0, 2.0])
        with self.assertRaises(ValueError):
            audit([1.0, 2.0, 1.0, 2.0])

    def test_shard_rows_validation(self):
        rows = [1.0, 2.0, 1.0, 2.0, 3.0, 1.0]
        for bad in (0, -1, True, "4", 1.5, float("nan"), None):
            with self.assertRaises(ValueError):
                audit(rows, shard_rows=bad)
        self.assertTrue(audit(rows, shard_rows=2.0)["ok"])

    def test_int_and_iterator_input(self):
        got = audit(iter([1, 2, 1, 2, 1, 1, 3, 4, 2]))
        self.assertTrue(got["ok"])
        self.assertEqual(got["n"], 3)
        got2 = audit(array("d", [1.0, 2.0, 1.0, 2.0, 1.0, 1.0, 3.0, 4.0, 2.0]))
        self.assertEqual(got, got2)


class FileIO(unittest.TestCase):
    def write(self, td, name, blob):
        p = Path(td) / name
        p.write_bytes(blob)
        return p

    def pack_file(self, recs, layout=0, n=None, magic=b"KTAU01\0\0", tail=b""):
        n = len(recs) if n is None else n
        out = [struct.pack("<8sQQ", magic, n, layout)]
        rec = struct.Struct("<ddd" if layout == 0 else "<ddQ")
        for r in recs:
            out.append(rec.pack(*r))
        return b"".join(out) + tail

    def test_layout0_layout1_agree(self):
        recs0 = [(1.0, 2.0, 1.5), (2.0, 1.0, 0.5), (3.0, 3.0, 2.0), (1.0, 2.0, 1.0)]
        recs1 = [(1.0, 2.0, 3), (2.0, 1.0, 1), (3.0, 3.0, 4), (1.0, 2.0, 2)]
        with tempfile.TemporaryDirectory() as td:
            a = audit_file(self.write(td, "a.bin", self.pack_file(recs0, 0)))
            b = audit_file(self.write(td, "b.bin", self.pack_file(recs1, 1)))
            self.assertEqual(a, b)
            self.assertEqual((a["n"], a["positive"], a["unique_pairs"]), (4, 4, 3))

    def test_layout1_max_count(self):
        recs = [(1.0, 2.0, 2 ** 53), (2.0, 1.0, 1), (3.0, 4.0, 2 ** 53)]
        with tempfile.TemporaryDirectory() as td:
            got = audit_file(self.write(td, "c.bin", self.pack_file(recs, 1)))
            Check.close(self, got, reference([(x, y, float(w)) for x, y, w in recs]))
        with tempfile.TemporaryDirectory() as td:
            bad = self.pack_file([(1.0, 2.0, 2 ** 53 + 2), (2.0, 1.0, 1)], 1)
            with self.assertRaises(ValueError):
                audit_file(self.write(td, "d.bin", bad))

    def test_bad_files(self):
        good = self.pack_file([(1.0, 2.0, 1.0), (2.0, 1.0, 1.0)])
        with tempfile.TemporaryDirectory() as td:
            cases = [
                good + b"\x00",                       # trailing byte
                good[:-1],                            # truncated
                self.pack_file([(1.0, 2.0, 1.0)], magic=b"KTAU02\0\0"),
                struct.pack("<8sQQ", b"KTAU01\0\0", 1, 7) + b"\x00" * 24,  # bad layout
                struct.pack("<8sQQ", b"KTAU01\0\0", 0, 0),           # n = 0
                struct.pack("<8sQQ", b"KTAU01\0\0", 2, 0) + b"\x00" * 24,  # short body
                self.pack_file([(1.0, 2.0, float("nan")), (2.0, 1.0, 1.0)]),
                self.pack_file([(1.0, 2.0, -0.5), (2.0, 1.0, 1.0)]),
                self.pack_file([(1.0, 2.0, 0.0), (2.0, 1.0, 0.0)]),   # no positive weight
            ]
            for i, blob in enumerate(cases):
                with self.assertRaises(ValueError, msg=f"case {i}"):
                    audit_file(self.write(td, "bad%d.bin" % i, blob))
            with self.assertRaises(OSError):
                audit_file(Path(td) / "missing.bin")

    def test_file_shard_invariance(self):
        recs = [(float(i % 7), float((i * 3) % 5), float(1 + i % 4)) for i in range(500)]
        blob = self.pack_file(recs)
        with tempfile.TemporaryDirectory() as td:
            p = self.write(td, "s.bin", blob)
            want = audit_file(p, shard_rows=1)
            for sr in (2, 17, 4096, 2 ** 80):
                self.assertEqual(audit_file(p, shard_rows=sr), want)

    def test_generated_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "g.bin"
            generate(p, 2000)
            a = audit_file(p)
            self.assertTrue(a["ok"])
            self.assertEqual(a["n"], 2000)
            p1 = Path(td) / "g1.bin"
            generate(p1, 2000, layout=1)
            b = audit_file(p1)
            self.assertTrue(b["ok"])
            self.assertEqual(b["n"], 2000)

    def test_cli_failure(self):
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.bin"
            bad.write_bytes(b"nonsense")
            proc = subprocess.run([sys.executable, "-B", str(root / "kendall.py"),
                                   "audit", str(bad)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            out = json.loads(proc.stdout)
            self.assertFalse(out["ok"])
            self.assertIn("error", out)


if __name__ == "__main__":
    unittest.main()

