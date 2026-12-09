import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from geomstat import MAGIC, audit, audit_file, generate

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample.bin"


def assert_close(testcase, actual, expected, rel=1e-12, abs_tol=1e-12):
    testcase.assertTrue(
        math.isclose(actual, expected, rel_tol=rel, abs_tol=abs_tol),
        f"{actual!r} != {expected!r}",
    )


def assert_close_stats(testcase, actual, expected, rel=1e-12, abs_tol=1e-12):
    for key in ("arith_mean", "geom_mean", "harm_mean", "log_sd", "gcv"):
        assert_close(testcase, actual[key], expected[key], rel, abs_tol)


def reference(rows):
    weights = [w for _, w in rows]
    total = math.fsum(weights)
    logs = [math.log(x) for x, _ in rows]
    mean_log = math.fsum(w * y for (_, w), y in zip(rows, logs)) / total
    variance = math.fsum(
        w * (y - mean_log) ** 2 for (_, w), y in zip(rows, logs)
    ) / total
    return {
        "arith_mean": math.fsum(w * x for x, w in rows) / total,
        "geom_mean": math.exp(mean_log),
        "harm_mean": total / math.fsum(w / x for x, w in rows),
        "log_sd": math.sqrt(variance),
        "gcv": math.sqrt(math.expm1(variance)),
    }


class GeomStatTest(unittest.TestCase):
    def test_weighted_pair(self):
        result = audit([1.0, 1.0, 4.0, 1.0], shard_rows=1)
        self.assertEqual((result["ok"], result["n"], result["positive"]), (True, 2, 2))
        self.assertAlmostEqual(result["arith_mean"], 2.5)
        self.assertAlmostEqual(result["geom_mean"], 2.0)
        self.assertAlmostEqual(result["harm_mean"], 1.6)
        self.assertAlmostEqual(result["log_sd"], math.log(2))
        self.assertAlmostEqual(result["gcv"], math.sqrt(math.expm1(math.log(2) ** 2)))

    def test_sample_matches_flat(self):
        expected = audit([2.0, 1.0, 3.0, 2.0, 8.0, 1.0, 10.0, 0.0])
        actual = audit_file(SAMPLE)
        self.assertEqual((actual["ok"], actual["n"], actual["positive"]), (True, 4, 3))
        assert_close_stats(self, actual, expected)

    def test_iterator_input(self):
        def values():
            yield from (1.0, 1.0, 4.0, 1.0)

        self.assertEqual(audit(values())["geom_mean"], 2.0)

    def test_high_baseline_one_percent_variation_is_resolved(self):
        rows = []
        for _ in range(1000):
            rows.extend((100_000_000.0 * 0.99, 1.0))
            rows.extend((100_000_000.0 * 1.01, 1.0))
        result = audit(rows)
        expected = reference(
            [(100_000_000.0 * 0.99, 1.0)] * 1000
            + [(100_000_000.0 * 1.01, 1.0)] * 1000
        )
        self.assertGreater(result["log_sd"], 0.009)
        self.assertGreater(result["gcv"], 0.009)
        assert_close_stats(self, result, expected, rel=1e-12, abs_tol=1e-14)

    def test_extreme_unit_scales(self):
        pairs = [(1.0, 1.0), (2.0, 2.0), (0.5, 1.0), (8.0, 1.0), (10.0, 3.0)]
        base = audit([value for pair in pairs for value in pair])
        expected = reference(pairs)
        assert_close_stats(self, base, expected, rel=1e-12, abs_tol=1e-14)

        for scale in (1e-300, 1e-100, 1e-3, 1.0, 1e3, 1e100, 1e300):
            scaled = audit([v for x, w in pairs for v in (x * scale, w)])
            self.assertTrue(math.isfinite(scaled["arith_mean"]))
            self.assertTrue(math.isfinite(scaled["geom_mean"]))
            self.assertTrue(math.isfinite(scaled["harm_mean"]))
            assert_close(self, scaled["arith_mean"], base["arith_mean"] * scale, rel=1e-12)
            assert_close(self, scaled["geom_mean"], base["geom_mean"] * scale, rel=1e-12)
            assert_close(self, scaled["harm_mean"], base["harm_mean"] * scale, rel=1e-12)
            assert_close(self, scaled["log_sd"], base["log_sd"], rel=1e-12, abs_tol=1e-12)
            assert_close(self, scaled["gcv"], base["gcv"], rel=1e-12, abs_tol=1e-12)

        for weight_scale in (1e-100, 1e-3, 7.0, 1e100):
            scaled_weights = audit([v for x, w in pairs for v in (x, w * weight_scale)])
            assert_close_stats(self, scaled_weights, base, rel=1e-12, abs_tol=1e-12)

    def test_reciprocal_transform(self):
        pairs = [(1.0, 1.0), (2.0, 2.0), (0.5, 1.0), (8.0, 1.0), (10.0, 3.0)]
        original = audit([v for pair in pairs for v in pair])
        inverse = audit([v for x, w in pairs for v in (1.0 / x, w)])

        assert_close(self, inverse["arith_mean"], 1.0 / original["harm_mean"], rel=1e-12)
        assert_close(self, inverse["harm_mean"], 1.0 / original["arith_mean"], rel=1e-12)
        assert_close(self, inverse["geom_mean"], 1.0 / original["geom_mean"], rel=1e-12)
        assert_close(self, inverse["log_sd"], original["log_sd"], rel=1e-12, abs_tol=1e-14)
        assert_close(self, inverse["gcv"], original["gcv"], rel=1e-12, abs_tol=1e-14)

    def test_reorder_split_merge_and_shard(self):
        canonical = [(1.0, 3.0), (4.0, 1.0), (2.0, 3.0), (7.5, 0.5)]
        canonical_flat = [v for row in canonical for v in row]
        expected = audit(canonical_flat)

        split_flat = []
        for x, weight in canonical:
            split_flat.extend((x, weight / 2.0, x, weight / 2.0))
        reversed_flat = [value for row in reversed(canonical) for value in row]
        reordered_flat = [
            canonical[2][0], canonical[2][1],
            canonical[0][0], canonical[0][1],
            canonical[3][0], canonical[3][1],
            canonical[1][0], canonical[1][1],
        ]
        variants = [canonical_flat, split_flat, reversed_flat, reordered_flat]
        for variant in variants:
            for shard in (1, 2, 3, 7, 4096):
                actual = audit(variant, shard_rows=shard)
                assert_close_stats(self, actual, expected, rel=1e-13, abs_tol=1e-14)

        for shard in (1, 2, 4096):
            self.assertEqual(audit(canonical_flat, shard_rows=shard), expected)

    def test_zero_weight_rows_do_not_mask_invalid_readings(self):
        result = audit([2.0, 0.0, 1.0, 2.0])
        self.assertEqual((result["n"], result["positive"]), (2, 1))
        self.assertEqual(result["arith_mean"], 1.0)

        with self.assertRaises(ValueError):
            audit([1.0, 0.0, math.nan, 1.0])
        with self.assertRaises(ValueError):
            audit([0.0, 0.0, 1.0, 1.0])
        with self.assertRaises(ValueError):
            audit([1.0, -0.0, math.inf, 1.0])

    def test_invalid_api_parameters(self):
        valid = [1.0, 1.0, 2.0, 1.0]
        for bad_shard in (0, -1, True, False, "4096", 4096.0):
            with self.subTest(bad_shard=bad_shard):
                with self.assertRaises(ValueError):
                    audit(valid, shard_rows=bad_shard)
                with self.assertRaises(ValueError):
                    audit_file(SAMPLE, shard_rows=bad_shard)

        for bad_rows in ([], [1.0], [1.0, "1.0"], [True, 1.0], ["1.0", 1.0],
                         "1.0,1.0", b"\x01\x02",
                         [1.0, math.nan], [math.inf, 1.0]):
            with self.subTest(bad_rows=bad_rows):
                with self.assertRaises(ValueError):
                    audit(bad_rows)

    def test_two_layouts_and_maximum_count(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            directory = Path(directory)
            float_path = directory / "float.bin"
            count_path = directory / "count.bin"
            generate(float_path, 1000, layout=0)
            generate(count_path, 1000, layout=1)

            float_result = audit_file(float_path, shard_rows=1)
            count_result = audit_file(count_path, shard_rows=4096)
            self.assertEqual(float_result["n"], 1000)
            self.assertEqual(count_result["n"], 1000)
            assert_close_stats(self, count_result, float_result, rel=1e-12, abs_tol=1e-12)

            max_count_path = directory / "max-count.bin"
            with max_count_path.open("wb") as output:
                output.write(MAGIC)
                output.write(struct.pack("<QQ", 1, 1))
                output.write(struct.pack("<dQ", 100_000_000.0, 2**53))
            maximum = audit_file(max_count_path)
            self.assertEqual((maximum["n"], maximum["positive"]), (1, 1))
            self.assertAlmostEqual(maximum["arith_mean"], 100_000_000.0, places=12)
            assert_close(self, maximum["geom_mean"], 100_000_000.0, rel=1e-14)
            self.assertAlmostEqual(maximum["harm_mean"], 100_000_000.0, places=12)
            self.assertEqual(maximum["log_sd"], 0.0)
            self.assertEqual(maximum["gcv"], 0.0)

            over_count_path = directory / "over-count.bin"
            with over_count_path.open("wb") as output:
                output.write(MAGIC)
                output.write(struct.pack("<QQ", 1, 1))
                output.write(struct.pack("<dQ", 1.0, 2**53 + 1))
            with self.assertRaises(ValueError):
                audit_file(over_count_path)

    def test_file_format_errors(self):
        raw = SAMPLE.read_bytes()
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            directory = Path(directory)

            truncated = directory / "truncated.bin"
            truncated.write_bytes(raw[:-1])
            with self.assertRaises(ValueError):
                audit_file(truncated)

            tiny = directory / "tiny.bin"
            tiny.write_bytes(MAGIC)
            with self.assertRaises(ValueError):
                audit_file(tiny)

            empty = directory / "empty.bin"
            empty.write_bytes(b"")
            with self.assertRaises(ValueError):
                audit_file(empty)

            extra = directory / "extra.bin"
            extra.write_bytes(raw + b"\x00")
            with self.assertRaises(ValueError):
                audit_file(extra)

            bad_magic = directory / "magic.bin"
            bad_magic.write_bytes(b"GEOM01\0\1" + raw[8:])
            with self.assertRaises(ValueError):
                audit_file(bad_magic)

            bad_layout = directory / "layout.bin"
            bad_layout.write_bytes(raw[:16] + struct.pack("<Q", 2) + raw[24:])
            with self.assertRaises(ValueError):
                audit_file(bad_layout)

            zero_only = directory / "zero-only.bin"
            zero_only.write_bytes(
                MAGIC + struct.pack("<QQ", 1, 0) + struct.pack("<dd", 2.0, 0.0)
            )
            with self.assertRaises(ValueError):
                audit_file(zero_only)

            zero_bad_reading = directory / "zero-bad.bin"
            zero_bad_reading.write_bytes(
                MAGIC + struct.pack("<QQ", 2, 0)
                + struct.pack("<dd", math.nan, 0.0)
                + struct.pack("<dd", 1.0, 1.0)
            )
            with self.assertRaises(ValueError):
                audit_file(zero_bad_reading)

    def test_extreme_finite_weights_remain_finite(self):
        result = audit([1.5e300, 1e308, 2.5e300, 1e308])
        for key in ("arith_mean", "geom_mean", "harm_mean", "log_sd", "gcv"):
            self.assertTrue(math.isfinite(result[key]), key)
        assert_close(self, result["arith_mean"], 2.0e300, rel=1e-12)
        assert_close(self, result["harm_mean"], 1.875e300, rel=1e-12)
        assert_close(self, result["geom_mean"], math.sqrt(3.75) * 1e300, rel=1e-12)
        self.assertAlmostEqual(result["log_sd"], math.log(2.5 / 1.5) / 2.0, delta=1e-12)

    def test_coefficient_of_variation_range_error(self):
        rows = [sys.float_info.min, 1.0, sys.float_info.max, 1.0]
        with self.assertRaises(ValueError) as context:
            audit(rows)
        self.assertIn("ACC_RANGE", str(context.exception))

    def test_cli_audit_emits_json(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(ROOT / "geomstat.py"), "audit", str(SAMPLE)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["n"], 4)

        failed = subprocess.run(
            [sys.executable, "-B", str(ROOT / "geomstat.py"), "audit",
             str(ROOT / "does-not-exist.bin")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(failed.returncode, 1)
        self.assertFalse(json.loads(failed.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
