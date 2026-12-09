import math
import struct
import tempfile
import unittest
from pathlib import Path

from demingstat import audit, audit_file, generate


def dataset(n=3000, dx=0.0, dy=0.0, sx=1.0, sy=1.0, ws=1.0, seed=7):
    rows = []
    s = seed
    for _ in range(n):
        s = (1103515245 * s + 12345) & 0x7FFFFFFF
        x = ((s >> 7) % 8192 - 4096) / 512
        s = (1103515245 * s + 12345) & 0x7FFFFFFF
        y = 2.5 * x + ((s >> 19) % 2048 - 1024) / 256 + 0.3
        w = 1 + (s >> 11) % 17
        rows += [dx + sx * x, dy + sy * y, ws * float(w)]
    return rows


class BasicAudit(unittest.TestCase):
    def test_two_points_on_a_line(self):
        report = audit([0, 1, 1, 2, 5, 1], shard_rows=1)
        self.assertEqual(report, dict(ok=True, n=2, positive=2, slope=2.0, intercept=1.0,
                                      orth_rmse=0.0, pearson_r=1.0, var_explained=1.0))

    def test_weighted_line_from_file(self):
        payload = struct.pack("<8sQQddddddddd", b"DEMG01\0\0", 3, 0,
                              1, 2, 2, 3, 6, 1, 5, 10, 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairs.bin"
            path.write_bytes(payload)
            self.assertEqual(audit_file(path), dict(ok=True, n=3, positive=3, slope=2.0,
                                                    intercept=0.0, orth_rmse=0.0,
                                                    pearson_r=1.0, var_explained=1.0))


class Invariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = dataset()
        cls.base = audit(cls.rows)

    def assertClose(self, got, want, rel=1e-9):
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got, want, delta=rel * max(1e-290, abs(want)))

    def test_translation(self):
        for d in (1e6, 1e12, 1e60, 1e160):
            sc = max(1.0, d * 1e-6)
            rep = audit(dataset(dx=d, dy=-0.7 * d, sx=sc, sy=sc))
            self.assertClose(rep["slope"], self.base["slope"])
            self.assertClose(rep["orth_rmse"], self.base["orth_rmse"] * sc)
            self.assertClose(rep["pearson_r"], self.base["pearson_r"])
            self.assertClose(rep["var_explained"], self.base["var_explained"])
            want = self.base["intercept"] * sc - 0.7 * d - self.base["slope"] * d
            self.assertAlmostEqual(rep["intercept"], want, delta=1e-6 * max(1.0, abs(want)))

    def test_anisotropic_scale_with_ratio_adjustment(self):
        for s, t in ((3.0, 0.5), (1e60, 1e-40), (1e-60, 1e60), (1e150, 1e150)):
            rep = audit(dataset(sx=s, sy=t), variance_ratio=t * t / (s * s))
            self.assertClose(rep["slope"], self.base["slope"] * t / s, 1e-8)
            self.assertClose(rep["intercept"], self.base["intercept"] * t, 1e-8)
            self.assertClose(rep["orth_rmse"], self.base["orth_rmse"] * t, 1e-8)
            self.assertClose(rep["pearson_r"], self.base["pearson_r"])
            self.assertClose(rep["var_explained"], self.base["var_explained"])

    def test_weight_scale(self):
        for ws in (1e-3, 7.25, 1e150, 1e300, 1e-300):
            rep = audit(dataset(ws=ws))
            for key in ("slope", "intercept", "orth_rmse", "pearson_r", "var_explained"):
                self.assertClose(rep[key], self.base[key])

    def test_shard_rows_and_zero_weight_rows(self):
        ref = self.base
        self.assertEqual(audit(self.rows, shard_rows=1), ref)
        self.assertEqual(audit(self.rows, shard_rows=10 ** 6), ref)
        padded = []
        for i in range(0, len(self.rows), 3):
            padded += self.rows[i:i + 3] + [1e300, -1e300, 0.0]
        rep = audit(padded)
        self.assertEqual(rep["n"], 2 * ref["n"])
        self.assertEqual(rep["positive"], ref["positive"])
        for key in ("slope", "intercept", "orth_rmse", "pearson_r", "var_explained"):
            self.assertEqual(rep[key], ref[key])

    def test_layouts_agree(self):
        with tempfile.TemporaryDirectory() as directory:
            p0 = Path(directory) / "a.bin"
            p1 = Path(directory) / "b.bin"
            generate(str(p0), 5000, layout=0)
            generate(str(p1), 5000, layout=1)
            r0 = audit_file(str(p0))
            r1 = audit_file(str(p1))
            self.assertEqual(r0["n"], r1["n"])
            self.assertEqual(r0["positive"], r1["positive"])
            for key in ("slope", "intercept", "orth_rmse", "pearson_r", "var_explained"):
                self.assertAlmostEqual(r0[key], r1[key], delta=1e-12 * max(1.0, abs(r0[key])))


class Degenerate(unittest.TestCase):
    def test_coincident_points(self):
        rep = audit([3, 4, 1, 3, 4, 2])
        self.assertEqual(rep, dict(ok=True, n=2, positive=2, slope=None, intercept=None,
                                   orth_rmse=None, pearson_r=None, var_explained=None))

    def test_vertical_spread_only(self):
        rep = audit([2, 1, 1, 2, 5, 1, 2, 9, 1])
        self.assertIsNone(rep["slope"])
        self.assertIsNone(rep["pearson_r"])

    def test_horizontal_line(self):
        rep = audit([1, 7, 1, 5, 7, 1, 9, 7, 1])
        self.assertEqual(rep["slope"], 0.0)
        self.assertEqual(rep["intercept"], 7.0)
        self.assertEqual(rep["orth_rmse"], 0.0)
        self.assertEqual(rep["var_explained"], 1.0)
        self.assertIsNone(rep["pearson_r"])

    def test_uncorrelated_ambiguous(self):
        rows = [0, 1, 1, 0, -1, 1, 1, 0, 1, -1, 0, 1]
        rep = audit(rows)  # lambda*Sxx == Syy: direction not unique
        self.assertIsNone(rep["slope"])
        self.assertIsNone(rep["var_explained"])
        self.assertEqual(rep["pearson_r"], 0.0)
        rep = audit(rows, variance_ratio=0.25)  # lambda*Sxx < Syy: vertical
        self.assertIsNone(rep["slope"])
        self.assertEqual(rep["pearson_r"], 0.0)
        rep = audit(rows, variance_ratio=4.0)  # lambda*Sxx > Syy: horizontal
        self.assertEqual(rep["slope"], 0.0)
        self.assertEqual(rep["intercept"], 0.0)
        self.assertAlmostEqual(rep["orth_rmse"], math.sqrt(0.5))
        self.assertAlmostEqual(rep["var_explained"], 0.75)


class Validation(unittest.TestCase):
    def test_bad_rows(self):
        for rows in ([0, 1, -1, 2, 5, 1],                # negative weight
                     [0, 1, float("nan"), 2, 5, 1],      # nan weight
                     [0, 1, float("inf"), 2, 5, 1],      # infinite weight
                     [float("nan"), 1, 0, 2, 5, 1],      # nan in zero-weight row
                     [0, float("inf"), 1, 2, 5, 1],      # infinite reading
                     [0, 1, 0, 2, 5, 0],                 # no positive weight
                     [1, 2, 3, 4],                       # length not a multiple of 3
                     [0, 1, True, 2, 5, 1],              # boolean is not a number
                     [0, 1, "1.0", 2, 5, 1]):            # text is not a number
            with self.assertRaises(ValueError, msg=repr(rows)):
                audit(rows)

    def test_bad_parameters(self):
        for ratio in (0.0, -1.0, float("nan"), float("inf"), "1.0", True):
            with self.assertRaises(ValueError, msg=repr(ratio)):
                audit([0, 1, 1, 2, 5, 1], variance_ratio=ratio)
        for shard in (0, -3, 2.5, True, "9"):
            with self.assertRaises(ValueError, msg=repr(shard)):
                audit([0, 1, 1, 2, 5, 1], shard_rows=shard)

    def test_bad_files(self):
        hdr = lambda n, layout=0: struct.pack("<8sQQ", b"DEMG01\0\0", n, layout)
        row = struct.pack("<ddd", 1.0, 2.0, 1.0)
        cases = [
            b"",                                     # empty
            b"DEMG01",                               # short header
            struct.pack("<8sQQ", b"DEMG02\0\0", 1, 0) + row,   # bad magic
            hdr(1, 2) + row,                         # unknown layout
            hdr(1) + row + b"x",                     # trailing byte
            hdr(2) + row,                            # truncated
            hdr(1) + struct.pack("<ddd", 1.0, 2.0, -1.0),      # negative weight
            hdr(1) + struct.pack("<ddd", 1.0, float("nan"), 1.0),  # nan reading
            hdr(1, 1) + struct.pack("<ddQ", 1.0, 2.0, 2 ** 53 + 2),  # count too big
        ]
        with tempfile.TemporaryDirectory() as directory:
            for i, payload in enumerate(cases):
                path = Path(directory) / ("bad%d.bin" % i)
                path.write_bytes(payload)
                with self.assertRaises(ValueError, msg="case %d" % i):
                    audit_file(str(path))
            with self.assertRaises(OSError):
                audit_file(str(Path(directory) / "missing.bin"))


if __name__ == "__main__":
    unittest.main()

