import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", ROOT / "tsaudit.py", *args],
                              cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)

    def fixture(self, name, values):
        path = self.directory / name
        path.write_bytes(struct.pack("<8sqq", b"TSER0001", len(values), 2) +
                         b"".join(struct.pack("<dd", 1.0, value) for value in values))
        return {"path": name}

    def weighted_fixture(self, name, rows):
        path = self.directory / name
        path.write_bytes(struct.pack("<8sqq", b"TSER0001", len(rows), 2) +
                         b"".join(struct.pack("<dd", w, x) for w, x in rows))
        return {"path": name}

    def audit(self, spec, code=0):
        path = self.directory / "run.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return self.cli("audit", path, code=code)

    def test_generator_roundtrip(self):
        first, second = (self.directory / name for name in ("a.bin", "b.bin"))
        for path in (first, second):
            self.cli("gen", path, "--rows", "42", "--period", "6", "--seed", "9")
        actual = first.read_bytes()
        self.assertEqual(actual, second.read_bytes())
        self.assertEqual(len(actual), 24 + 42 * 16)
        self.assertEqual(struct.unpack_from("<8sqq", actual), (b"TSER0001", 42, 6))

    def test_alternating_short_lags(self):
        path = self.fixture("alternating.bin", [-1, 1] * 12)
        result = self.audit(dict(path, op="acf", max_lag=3))
        self.assertTrue(result["ok"])
        self.assertEqual((result["rows"], result["shards"]), (24, 1))
        self.assertEqual(result["acf"][0], 1)
        self.assertLess(result["acf"][1], -0.8)
        self.assertGreater(result["acf"][2], 0.8)

    def test_weighted_recent_reading(self):
        path = self.fixture("step.bin", [0, 0, 4])
        result = self.audit(dict(path, op="ewma", alpha=0.5))
        self.assertEqual((result["mean"], result["variance"], result["stddev"]), (2, 4, 2))

    def test_period_and_constant(self):
        path = self.fixture("repeat.bin", [0, 2] * 6)
        constant = self.fixture("constant.bin", [3] * 6)
        result = self.audit({"name": "period", "tasks": [
            dict(path, op="season", period=2),
            dict(path, op="season", period=1),
            dict(constant, op="season", period=2),
        ]})
        self.assertEqual(result["name"], "period")
        self.assertEqual([item["season_r2"] for item in result["tasks"]], [1, 0, 0])

    def test_task_errors_and_order(self):
        path = self.fixture("short.bin", [1, 2])
        result = self.audit({"tasks": [
            dict(path, op="acf", max_lag=-1),
            dict(path, op="season", period=2),
            dict(op="acf", path="absent.bin", max_lag=1),
        ]}, code=1)
        self.assertFalse(result["ok"])
        self.assertEqual([item.get("error_code") for item in result["tasks"]],
                         ["ERR_ARGUMENT", None, "ERR_IO"])

    def test_full_lag_range_and_shard_equality(self):
        values = [((i * 37) % 13) - 6 + 0.25 * (i % 5) for i in range(2000)]
        path = self.fixture("lag.bin", values)
        first = self.audit(dict(path, op="acf", max_lag=256, shards=1))
        self.assertTrue(first["ok"])
        self.assertEqual(len(first["acf"]), 257)
        self.assertEqual(first["acf"][0], 1)
        for shards in (3, 16, 128, 256):
            other = self.audit(dict(path, op="acf", max_lag=256, shards=shards))
            self.assertEqual(other["acf"], first["acf"])
            self.assertEqual(other["autocov"], first["autocov"])
            self.assertEqual(other["shards"], shards)
        self.audit(dict(path, op="acf", max_lag=257), code=1)

    def test_short_record_clamps_shards(self):
        path = self.fixture("tiny.bin", [1.0, -2.0, 3.0])
        acf = self.audit(dict(path, op="acf", max_lag=5, shards=100))
        self.assertTrue(acf["ok"])
        self.assertEqual(acf["shards"], 3)
        self.assertEqual(len(acf["acf"]), 6)
        self.assertTrue(all(math.isfinite(v) for v in acf["acf"] + acf["autocov"]))
        ewma = self.audit(dict(path, op="ewma", alpha=0.5, shards=999))
        self.assertEqual(ewma["shards"], 3)
        self.assertTrue(math.isfinite(ewma["variance"]))

    def test_shift_and_unit_invariance(self):
        rows = [(1.0 + (i % 7) * 0.13,
                 2.0 * math.sin(i / 4.0) + (i % 24) * 0.07)
                for i in range(3000)]
        base = self.weighted_fixture("w_base.bin", rows)
        shifted = self.weighted_fixture("w_shift.bin", [(w, x + 1e9) for w, x in rows])
        scaled = self.weighted_fixture("w_scale.bin", [(w, x * 1e3) for w, x in rows])
        reweighted = self.weighted_fixture("w_weight.bin", [(w * 1e3, x) for w, x in rows])

        def acf(task_path):
            return self.audit(dict(task_path, op="acf", max_lag=64, shards=8))["acf"]

        def season(task_path, period):
            return self.audit(dict(task_path, op="season", period=period))["season_r2"]

        tol = 2e-10

        def within(a, b):
            return abs(a - b) <= tol * max(1.0, abs(a), abs(b))

        # Scale and uniform weight rescaling must hold the tight tolerance:
        # neither loses representable digits of the values.
        for k in range(65):
            self.assertTrue(within(acf(base)[k], acf(scaled)[k]))
            self.assertTrue(within(acf(base)[k], acf(reweighted)[k]))
        # A 1e9 shift is only representable in binary64 to about seven
        # fractional digits, so normalized statistics can only agree to that
        # encoding floor (a few e-8 relative); the README grants two mean
        # ULPs for large offsets.  Assert the shift stays at that floor and
        # never drifts further (the old raw-moment code diverged to order 1).
        for k in range(65):
            scale = max(1.0, abs(acf(base)[k]), abs(acf(shifted)[k]))
            self.assertLessEqual(abs(acf(base)[k] - acf(shifted)[k]) / scale, 2e-8)
        for period in (1, 7, 24, 97):
            reference = season(base, period)
            for other in (scaled, reweighted):
                self.assertTrue(within(reference, season(other, period)))
            shifted_r2 = season(shifted, period)
            self.assertLessEqual(abs(reference - shifted_r2), 2e-8)

    def test_ewma_shift_and_shard_invariance(self):
        rows = [(1.0 + (i % 5) * 0.2, ((i * 11) % 17) - 8) for i in range(4000)]
        base = self.weighted_fixture("e_base.bin", rows)
        shifted = self.weighted_fixture("e_shift.bin", [(w, x + 1e9) for w, x in rows])
        one = self.audit(dict(base, op="ewma", alpha=0.05, shards=1))
        many = self.audit(dict(base, op="ewma", alpha=0.05, shards=32))
        self.assertEqual(one["variance"], many["variance"])
        self.assertEqual(one["mean"], many["mean"])
        moved = self.audit(dict(shifted, op="ewma", alpha=0.05, shards=4))
        self.assertAlmostEqual(one["variance"], moved["variance"], delta=2e-10 * max(
            1.0, abs(one["variance"]), abs(moved["variance"])))
        self.assertGreaterEqual(one["variance"], 0.0)

    def test_constant_inputs_are_finite_zeros(self):
        path = self.fixture("flat.bin", [4.25] * 500)
        acf = self.audit(dict(path, op="acf", max_lag=10, shards=4))
        self.assertTrue(all(v == 0 for v in acf["acf"]))
        self.assertTrue(all(v == 0 for v in acf["autocov"]))
        ewma = self.audit(dict(path, op="ewma", alpha=0.2, shards=4))
        self.assertEqual((ewma["mean"], ewma["variance"], ewma["stddev"]), (4.25, 0.0, 0.0))
        season = self.audit(dict(path, op="season", period=8))
        self.assertEqual(season["season_r2"], 0.0)


if __name__ == "__main__":
    unittest.main()
