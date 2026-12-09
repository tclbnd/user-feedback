from array import array
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import unittest

import kdestat

DIM_KEYS = [
    "std", "iqr", "bandwidth", "grid_mass", "roughness",
    "differential_entropy", "renyi2_entropy", "mode_z",
    "peak_scaled_density", "n_eff",
]


def make_rows(m=5000, seed=7):
    rng = random.Random(seed)
    rows = []
    for i in range(m):
        x = rng.gauss(-1.2, 0.7) if i % 2 else rng.gauss(2.0, 1.0)
        w = 0.0 if i % 13 == 0 else 0.5 + (i % 5) * 0.5
        rows.extend([x, w])
    return rows


class BasicKdeTests(unittest.TestCase):
    def test_symmetric_unit_weights(self):
        rows = [
            -3.0, 1.0,
            -2.0, 1.0,
            -1.0, 1.0,
            0.0, 1.0,
            1.0, 1.0,
            2.0, 1.0,
            3.0, 1.0,
        ]
        res = kdestat.audit(rows, grid_size=33)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 7)
        self.assertEqual(res["positive"], 7)
        self.assertAlmostEqual(res["mean"], 0.0, places=9)
        self.assertGreater(res["bandwidth"], 0.0)
        self.assertGreater(res["grid_mass"], 0.9)
        self.assertLessEqual(res["grid_mass"], 1.05)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "w.bin"
            kdestat.generate(p, rows=120, seed=5)
            res = kdestat.audit_file(p, grid_size=32)
            self.assertTrue(res["ok"])
            self.assertEqual(res["n"], 120)
            self.assertGreater(res["roughness"], 0.0)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            kdestat.audit([1.0, -1.0])
        with self.assertRaises(ValueError):
            kdestat.audit([1.0, 1.0, 2.0, 1.0], grid_size=4)


class ConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = make_rows()
        cls.base = kdestat.audit(cls.rows, grid_size=64)

    def test_translation_invariance_huge_offset(self):
        # At a realistic field baseline (1e9, float64 ulp ~1.16e-7) all shape
        # statistics must agree to within a few ulps of input quantization;
        # pure-computation outputs (grid_mass, n_eff, mode_z) are bitwise exact.
        offset = 1e9
        shifted = [v + (offset if i % 2 == 0 else 0.0) for i, v in enumerate(self.rows)]
        r = kdestat.audit(shifted, grid_size=64)
        for k in DIM_KEYS:
            self.assertTrue(math.isclose(self.base[k], r[k], rel_tol=2e-8, abs_tol=1e-12), k)
        self.assertEqual(self.base["grid_mass"], r["grid_mass"])
        self.assertEqual(self.base["n_eff"], r["n_eff"])
        self.assertTrue(math.isclose(self.base["mode_z"], r["mode_z"], rel_tol=1e-15))
        self.assertTrue(math.isclose(r["mean"], self.base["mean"] + offset, rel_tol=1e-9))
        for k, v in r.items():
            if isinstance(v, float):
                self.assertTrue(math.isfinite(v), k)

    def test_translation_invariance_representability_floor(self):
        # Beyond ~1e10 the shifted inputs themselves lose sub-ulp precision;
        # the algorithm must stay stable and finite and degrade no faster than
        # the input quantization (relative error ~ ulp(offset) / spread).
        for offset in (1e10, 1e12):
            shifted = [v + (offset if i % 2 == 0 else 0.0) for i, v in enumerate(self.rows)]
            r = kdestat.audit(shifted, grid_size=64)
            floor = math.ldexp(1.0, math.floor(math.log2(offset)) - 52) / self.base["std"]
            for k in DIM_KEYS:
                denom = max(abs(self.base[k]), 1e-12)
                rel = abs(r[k] - self.base[k]) / denom
                self.assertLess(rel, max(1e-6, floor * 10.0), (offset, k))
                if isinstance(r[k], float):
                    self.assertTrue(math.isfinite(r[k]), k)

    def test_scale_transform_identities(self):
        for s in (3.7, -2.5, 0.31):
            scaled = [v * s if i % 2 == 0 else v for i, v in enumerate(self.rows)]
            r = kdestat.audit(scaled, grid_size=64)
            self.assertTrue(math.isclose(r["std"], abs(s) * self.base["std"], rel_tol=1e-12))
            self.assertTrue(math.isclose(r["iqr"], abs(s) * self.base["iqr"], rel_tol=1e-12))
            self.assertTrue(math.isclose(r["bandwidth"], abs(s) * self.base["bandwidth"], rel_tol=1e-12))
            self.assertTrue(math.isclose(r["grid_mass"], self.base["grid_mass"], rel_tol=1e-12))
            self.assertTrue(math.isclose(r["roughness"], self.base["roughness"], rel_tol=1e-12))
            self.assertTrue(math.isclose(r["peak_scaled_density"],
                                         self.base["peak_scaled_density"], rel_tol=1e-12))
            want_de = self.base["differential_entropy"] + self.base["grid_mass"] * math.log(abs(s))
            self.assertTrue(math.isclose(r["differential_entropy"], want_de, rel_tol=1e-10, abs_tol=1e-12))
            want_r2 = self.base["renyi2_entropy"] + math.log(abs(s))
            self.assertTrue(math.isclose(r["renyi2_entropy"], want_r2, rel_tol=1e-10, abs_tol=1e-12))

    def test_weight_rescaling_tight_invariant(self):
        # Weight-unit changes must leave every statistic invariant; IEEE
        # arithmetic allows only last-ulp differences across magnitudes.
        for ws in (1000.0, 0.001, 1e9):
            rw = kdestat.audit([v * ws if i % 2 else v for i, v in enumerate(self.rows)], grid_size=64)
            for k in DIM_KEYS + ["mean"]:
                self.assertTrue(
                    math.isclose(self.base[k], rw[k], rel_tol=1e-12, abs_tol=1e-14),
                    (ws, k, self.base[k], rw[k]),
                )

    def test_record_order_permutation_bitwise_identical(self):
        pairs = list(zip(self.rows[0::2], self.rows[1::2]))
        random.Random(11).shuffle(pairs)
        flat = [v for pair in pairs for v in pair]
        rp = kdestat.audit(flat, grid_size=64)
        for k in DIM_KEYS + ["mean", "positive", "n"]:
            self.assertEqual(self.base[k], rp[k], k)

    def test_batch_split_and_shard_rows_identical(self):
        pairs = list(zip(self.rows[0::2], self.rows[1::2]))
        batches = pairs[:1700], pairs[1700:3333], pairs[3333:]
        merged = [v for pair in batches[0] + batches[1] + batches[2] for v in pair]
        rb = kdestat.audit(merged, grid_size=64)
        for k in DIM_KEYS + ["mean"]:
            self.assertEqual(self.base[k], rb[k], k)
        for sr in (1, 7, 4096, 10 ** 9):
            self.assertEqual(self.base, kdestat.audit(self.rows, grid_size=64, shard_rows=sr))

    def test_array_input_and_determinism(self):
        self.assertEqual(self.base, kdestat.audit(array("d", self.rows), grid_size=64))
        self.assertEqual(self.base, kdestat.audit(self.rows, grid_size=64))


class DegenerateAndRejectionTests(unittest.TestCase):
    def test_constant_input_degenerate(self):
        for cst in ([5.0, 1.0, 5.0, 2.0, 5.0, 3.0], [7.0, 0.25]):
            r = kdestat.audit(cst, grid_size=64)
            self.assertEqual(r["std"], 0.0)
            self.assertEqual(r["iqr"], 0.0)
            self.assertEqual(r["bandwidth"], 0.0)
            self.assertEqual(r["grid_mass"], 0.0)
            self.assertEqual(r["roughness"], 0.0)
            self.assertEqual(r["peak_scaled_density"], 0.0)
            self.assertIsNone(r["differential_entropy"])
            self.assertIsNone(r["renyi2_entropy"])
            self.assertIsNone(r["mode_z"])

    def test_zero_weights_excluded(self):
        r = kdestat.audit([1.0, 0.0, 2.0, 1.0, 3.0, 0.0, 4.0, 2.0], grid_size=16)
        self.assertEqual((r["n"], r["positive"]), (4, 2))
        self.assertAlmostEqual(r["n_eff"], 9.0 / 5.0, places=12)

    def test_invalid_records_rejected(self):
        bad_records = [
            [1.0, 0.0, float("nan"), 0.0],
            [float("inf"), 1.0, 1.0, 1.0],
            [1.0, -1.0],
            [1.0, float("nan")],
            [1.0, float("-inf")],
            [1.0, 0.0, 2.0, 0.0],
        ]
        for rows in bad_records:
            with self.assertRaises(ValueError):
                kdestat.audit(rows, grid_size=16)

    def test_parameter_validation(self):
        rows = make_rows(200)
        for gs in (7, 257, 64.0, True, False):
            with self.assertRaises(ValueError):
                kdestat.audit(rows, grid_size=gs)
        kdestat.audit(rows, grid_size=8)
        kdestat.audit(rows, grid_size=256)
        for bs in (0.09, 10.01, float("nan"), float("inf"), 0.0, -1.0, True):
            with self.assertRaises(ValueError):
                kdestat.audit(rows, bw_scale=bs)
        for sr in (0, -3, 1.5):
            with self.assertRaises(ValueError):
                kdestat.audit(rows, shard_rows=sr)
        with self.assertRaises(ValueError):
            kdestat.audit([1.0])
        with self.assertRaises(ValueError):
            kdestat.audit([])

    def test_weighted_quantile_midpoint(self):
        # Unique values 0, 1, 2 with weights 1, 100, 1; W = 102.
        # Cumulative-weight midpoints: u1 = 0.5/102, u2 = 51/102, u3 = 101.5/102.
        # p = 0.25 lies between u1 and u2; p = 0.75 lies between u2 and u3.
        r = kdestat.audit([0.0, 1.0, 1.0, 100.0, 2.0, 1.0], grid_size=16)
        u1, u2, u3 = 0.5 / 102.0, 51.0 / 102.0, 101.5 / 102.0
        q25 = (0.25 - u1) / (u2 - u1)
        q75 = 1.0 + (0.75 - u2) / (u3 - u2)
        self.assertAlmostEqual(r["iqr"], q75 - q25, places=12)
        # End clamping outside the first/last midpoint.
        r2 = kdestat.audit([0.0, 1.0, 1.0, 100.0, 2.0, 1.0], grid_size=16, bw_scale=2.0)
        self.assertTrue(math.isfinite(r2["bandwidth"]))

    def test_max_grid_with_huge_offset_finite(self):
        rows = make_rows(2000)
        shifted = [v + (1e10 if i % 2 == 0 else 0.0) for i, v in enumerate(rows)]
        r = kdestat.audit(shifted, grid_size=256)
        for k, v in r.items():
            if isinstance(v, float):
                self.assertTrue(math.isfinite(v), k)
        self.assertGreaterEqual(r["mode_z"], -4.0)
        self.assertLessEqual(r["mode_z"], 4.0)


class FileFormatTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = Path(self._td.name)
        self.good = self.td / "good.bin"
        kdestat.generate(self.good, rows=300, seed=3)

    def tearDown(self):
        self._td.cleanup()

    def write_corrupt(self, name, data):
        p = self.td / name
        p.write_bytes(data)
        return p

    def test_file_rejections(self):
        raw = self.good.read_bytes()
        cases = {
            "bad_magic": b"XXXXXXXX" + raw[8:],
            "n_zero": raw[:8] + struct.pack("<Q", 0) + raw[16:],
            "reserved": raw[:16] + struct.pack("<Q", 7) + raw[24:],
            "truncated": raw[:-16],
            "trailing": raw + b"\x00",
            "short_header": raw[:10],
        }
        for name, data in cases.items():
            p = self.write_corrupt(name + ".bin", data)
            with self.assertRaises(ValueError, msg=name):
                kdestat.audit_file(p)
        with self.assertRaises(OSError):
            kdestat.audit_file(self.td / "missing.bin")

    def test_cli_error_contract(self):
        raw = self.good.read_bytes()
        bad = self.write_corrupt("bad.bin", raw[:-16])
        cp = subprocess.run(
            [sys.executable, "-B", str(Path(kdestat.__file__).resolve()), "audit", str(bad)],
            capture_output=True, text=True, cwd=Path(kdestat.__file__).resolve().parent,
        )
        payload = json.loads(cp.stdout)
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(payload["ok"])
        self.assertIn("error", payload)
        cp2 = subprocess.run(
            [sys.executable, "-B", str(Path(kdestat.__file__).resolve()),
             "audit", str(self.good), "--grid-size", "64"],
            capture_output=True, text=True, cwd=Path(kdestat.__file__).resolve().parent,
        )
        self.assertEqual(cp2.returncode, 0)
        self.assertTrue(json.loads(cp2.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
