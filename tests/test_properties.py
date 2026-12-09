import math
import random
import tempfile
import unittest
from pathlib import Path

from circstat import audit, audit_file, generate

TAU = float.fromhex("0x1.921fb54442d18p+2")
PI = float.fromhex("0x1.921fb54442d18p+1")
FIELDS = "R_bar mean_angle V s_circ R2_bar skewness kurtosis".split()


class Invariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng = random.Random(7)
        cls.rows = []
        for _ in range(200):
            cls.rows += [rng.uniform(-3, 3), rng.uniform(0.1, 3)]
        cls.base = audit(cls.rows)

    def assertClose(self, left, right, tol=2e-12):
        for key in FIELDS:
            x, y = left[key], right[key]
            if x is None or y is None:
                self.assertIs(x, y, key)
            else:
                self.assertAlmostEqual(x, y, delta=tol, msg=key)

    def test_rotation_moves_only_mean(self):
        rot = audit(self.rows, period_offset=1.1)
        for key in FIELDS:
            if key != "mean_angle":
                self.assertEqual(rot[key], self.base[key], key)
        expect = (self.base["mean_angle"] + 1.1 + PI) % TAU - PI
        self.assertAlmostEqual(rot["mean_angle"], expect, delta=1e-15)

    def test_mirror_flips_mean_and_skew(self):
        mir = audit([v for i in range(0, len(self.rows), 2)
                     for v in (-self.rows[i], self.rows[i + 1])])
        self.assertAlmostEqual(mir["mean_angle"], -self.base["mean_angle"], delta=2e-12)
        self.assertAlmostEqual(mir["skewness"], -self.base["skewness"], delta=2e-12)
        for key in ("R_bar", "V", "s_circ", "R2_bar", "kurtosis"):
            self.assertAlmostEqual(mir[key], self.base[key], delta=2e-12, msg=key)

    def test_weight_scale_shuffle_and_zero_rows(self):
        scaled = audit([v for i in range(0, len(self.rows), 2)
                        for v in (self.rows[i], self.rows[i + 1] * 13.7)])
        self.assertClose(scaled, self.base)
        pairs = list(zip(self.rows[0::2], self.rows[1::2]))
        random.Random(3).shuffle(pairs)
        self.assertClose(audit([v for p in pairs for v in p]), self.base)
        zeros = audit(self.rows + [1.9, 0.0, -2.4, 0.0])
        self.assertClose(zeros, self.base)
        self.assertEqual((zeros["n"], zeros["positive"]), (202, 200))

    def test_exact_opposites_cancel(self):
        rows = []
        x = 0.0
        while x < 3.0:
            rows += [x, 1.0, x + PI, 1.0]
            x += 0.25
        res = audit(rows)
        self.assertEqual(res["R_bar"], 0.0)
        self.assertEqual(res["V"], 1.0)
        for key in ("mean_angle", "s_circ", "skewness", "kurtosis"):
            self.assertIsNone(res[key], key)
        self.assertIsNotNone(res["R2_bar"])
        one = audit([0.5, 1.0, 0.5 + PI, 1.0])
        self.assertEqual(one["R_bar"], 0.0)
        self.assertEqual(one["R2_bar"], 1.0)

    def test_coincident_directions_are_exact(self):
        same = audit([0.7, 1.0, 0.7, 3.0, 0.7, 2.0])
        self.assertEqual(same["R_bar"], 1.0)
        self.assertEqual(same["V"], 0.0)
        self.assertEqual(same["s_circ"], 0.0)
        self.assertEqual(same["R2_bar"], 1.0)
        self.assertEqual(same["skewness"], 0.0)
        self.assertEqual(same["kurtosis"], 1.0)
        self.assertEqual(same["mean_angle"], 0.7)
        turns = audit([0.0, 2.0, TAU, 1.0, -TAU, 1.0])
        self.assertEqual(turns["R_bar"], 1.0)
        self.assertEqual(turns["mean_angle"], 0.0)

    def test_mean_angle_range(self):
        for offset in (0.0, 3.1, -3.1, 100.0, -100.0):
            res = audit([0.2, 1.0, 0.9, 1.0], period_offset=offset)
            self.assertGreaterEqual(res["mean_angle"], -PI)
            self.assertLess(res["mean_angle"], PI)

    def test_invalid_readings_rejected(self):
        for bad in ([1.0, -1.0], [float("nan"), 1.0], [1.0, float("inf")],
                    [float("inf"), 0.0], [], [0.3, 0.0]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                audit(bad)
        with self.assertRaises(ValueError):
            audit([0.1, 1.0], period_offset=float("nan"))
        with self.assertRaises(ValueError):
            audit([0.1, 1.0], shard_rows=0)

    def test_shard_size_and_offset_on_files(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = generate(Path(folder) / "s.bin", 5000)
            first = audit_file(path)
            self.assertEqual(first, audit_file(path, shard_rows=1))
            self.assertEqual(first, audit_file(path, shard_rows=10 ** 9))
            shifted = audit_file(path, period_offset=-2.0)
            expect = (first["mean_angle"] - 2.0 + PI) % TAU - PI
            self.assertAlmostEqual(shifted["mean_angle"], expect, delta=1e-15)


if __name__ == "__main__":
    unittest.main()
