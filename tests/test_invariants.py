from array import array
import json
import math
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from mstat import MAGIC, audit, audit_file

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("median", "mad", "huber_location", "huber_scale",
          "outlier_weight_fraction", "standard_deviation_ratio",
          "tukey_location", "tukey_scale")
LOCATION = ("median", "huber_location", "tukey_location")
SCALE = ("mad", "huber_scale", "tukey_scale")
SCALED = LOCATION + SCALE
DIMENSIONLESS = ("outlier_weight_fraction", "standard_deviation_ratio")


def close(testcase, actual, expected, rel=1e-10):
    testcase.assertAlmostEqual(
        actual, expected,
        delta=rel * max(1.0, abs(actual), abs(expected)))


def flat(rows):
    out = []
    for x, w in rows:
        out.extend((x, w))
    return out


class WeightedMedian(unittest.TestCase):
    def test_half_split_returns_midpoint(self):
        r = audit(flat([(1.0, 1.0), (4.0, 1.0)]))
        self.assertEqual(r["median"], 2.5)

    def test_weights_decide_position(self):
        r = audit(flat([(0.0, 1.0), (10.0, 3.0)]))
        self.assertEqual(r["median"], 10.0)

    def test_split_among_distinct_value_runs(self):
        r = audit(flat([(-3.0, 1.0), (1.0, 1.0), (1.0, 1.0),
                        (7.0, 1.0), (7.0, 1.0), (7.0, 1.0)]))
        self.assertEqual(r["median"], 4.0)

    def test_many_tied_readings_at_half_boundary_is_deterministic(self):
        rows = [(5.0, 0.5), (5.0, 0.5), (9.0, 0.5), (9.0, 0.5)]
        first = audit(flat(rows))
        self.assertEqual(first["median"], 7.0)
        shuffled = audit(flat(rows[::-1]))
        self.assertEqual(shuffled, first)

    def test_weighted_mad(self):
        # distances from median 0 are 1 (weight 3) and 9 (weight 1);
        # the half mass falls inside the distance-1 group -> mad 1.
        r = audit(flat([(-1.0, 2.0), (1.0, 1.0), (9.0, 1.0)]))
        self.assertEqual(r["median"], 0.0)
        self.assertEqual(r["mad"], 1.0)


class AffineInvariance(unittest.TestCase):
    def setUp(self):
        self.base = audit(flat([
            (-7.5, 0.5), (-2.0, 1.25), (0.0, 2.0), (1.5, 1.0),
            (3.25, 1.75), (8.0, 0.4), (12.0, 0.1), (100.0, 0.0),
        ]))

    def test_translation(self):
        shift = 1.0e12
        moved = audit(flat([
            (-7.5 + shift, 0.5), (-2.0 + shift, 1.25),
            (0.0 + shift, 2.0), (1.5 + shift, 1.0),
            (3.25 + shift, 1.75), (8.0 + shift, 0.4),
            (12.0 + shift, 0.1), (100.0 + shift, 0.0),
        ]))
        for name in LOCATION:
            close(self, moved[name], self.base[name] + shift)
        # Baseline 1e12 leaves only ~1e-4 absolute resolution for residuals,
        # so compare scales and dimensionless outputs on a relative basis.
        for name in SCALE + DIMENSIONLESS:
            close(self, moved[name], self.base[name], rel=1e-5)

    def test_positive_and_negative_scaling(self):
        for s in (37.0, -37.0, 1.0e-9, -1.0e7):
            scaled = audit(flat([
                (-7.5 * s, 0.5), (-2.0 * s, 1.25), (0.0 * s, 2.0),
                (1.5 * s, 1.0), (3.25 * s, 1.75), (8.0 * s, 0.4),
                (12.0 * s, 0.1), (100.0 * s, 0.0),
            ]))
            for name in LOCATION:
                close(self, scaled[name], self.base[name] * s)
            for name in SCALE:
                close(self, scaled[name], self.base[name] * abs(s))
            for name in DIMENSIONLESS:
                self.assertAlmostEqual(scaled[name], self.base[name],
                                       places=10, msg=(name, s))

    def test_weight_rescaling_order_shards_zero_weight_and_splits(self):
        rows = [(-7.5, 0.5), (-2.0, 1.25), (0.0, 2.0), (1.5, 1.0),
                (3.25, 1.75), (8.0, 0.4), (12.0, 0.1)]
        reference = audit(flat(rows))
        for factor in (1.0e12, 1.0e-12, 7.77):
            grown = audit(flat([(x, w * factor) for x, w in rows]))
            for name in FIELDS:
                self.assertAlmostEqual(grown[name], reference[name],
                                       places=10, msg=(name, factor))
        reordered = audit(flat(rows[::-1]))
        self.assertEqual(reordered, reference)
        with_outliers = audit(flat(rows + [(1.0e9, 0.0), (-1.0e9, 0.0)]))
        self.assertEqual(with_outliers["n"], len(rows) + 2)
        self.assertEqual(with_outliers["positive"], reference["positive"])
        for name in FIELDS:
            self.assertEqual(with_outliers[name], reference[name])
        split = audit(flat([
            (-7.5, 0.25), (-7.5, 0.25), (-2.0, 1.25), (0.0, 0.75),
            (0.0, 0.75), (0.0, 0.5), (1.5, 1.0), (3.25, 1.75),
            (8.0, 0.4), (12.0, 0.1),
        ]))
        for name in FIELDS:
            self.assertAlmostEqual(split[name], reference[name], places=12)
        for shard in (1, 2, 3, 7, 4096):
            self.assertEqual(
                audit(flat(rows), shard_rows=shard), reference)


class Degenerate(unittest.TestCase):
    def test_majority_weight_on_one_reading(self):
        r = audit(flat([(4.0, 6.0), (4.0, 1.0), (-9.0, 2.0),
                        (100.0, 1.0), (50.0, 0.0)]))
        self.assertEqual(r["n"], 5)
        self.assertEqual(r["positive"], 4)
        self.assertEqual(r["median"], 4.0)
        self.assertEqual(r["mad"], 0.0)
        self.assertEqual(r["huber_location"], 4.0)
        self.assertEqual(r["huber_scale"], 0.0)
        self.assertEqual(r["tukey_location"], 4.0)
        self.assertEqual(r["tukey_scale"], 0.0)
        self.assertIsNone(r["standard_deviation_ratio"])
        self.assertAlmostEqual(r["outlier_weight_fraction"], 3.0 / 10.0)

    def test_constant_sample_has_zero_outlier_fraction(self):
        r = audit(flat([(17.0, 2.0), (17.0, 1.0)]))
        self.assertEqual(r["mad"], 0.0)
        self.assertEqual(r["outlier_weight_fraction"], 0.0)
        self.assertIsNone(r["standard_deviation_ratio"])

    def test_zero_weight_only_rows_are_rejected(self):
        with self.assertRaises(ValueError):
            audit(flat([(1.0, 0.0), (2.0, 0.0)]))


class InvalidInput(unittest.TestCase):
    def test_negative_and_nonfinite_values(self):
        bad = [
            [(0.0, -1.0)],
            [(float("nan"), 1.0)],
            [(1.0, float("inf"))],
            [(float("inf"), 1.0)],
            [(float("-inf"), 1.0)],
            [(1.0, float("nan"))],
        ]
        for rows in bad:
            with self.assertRaises(ValueError, msg=rows):
                audit(flat(rows))

    def test_empty_and_odd_flat_sequences(self):
        with self.assertRaises(ValueError):
            audit([])
        with self.assertRaises(ValueError):
            audit([1.0])
        with self.assertRaises(ValueError):
            audit(array("d", [1.0, 1.0, 2.0]))

    def test_bad_tuning_parameters(self):
        rows = flat([(0.0, 1.0), (1.0, 1.0)])
        for kwargs in ({"huber_k": 0.0}, {"huber_k": -1.0},
                       {"huber_k": float("inf")}, {"huber_k": float("nan")},
                       {"huber_k": True}, {"huber_k": False},
                       {"shard_rows": 0}, {"shard_rows": -1},
                       {"shard_rows": True}, {"shard_rows": 1.5}):
            with self.assertRaises(ValueError, msg=kwargs):
                audit(rows, **kwargs)

    def test_non_numeric_input_rejected(self):
        with self.assertRaises(ValueError):
            audit([1, "x", 2, 1])


class FileParity(unittest.TestCase):
    def _write(self, path, rows):
        with open(path, "wb") as fh:
            fh.write(struct.pack("<8sQQ", MAGIC, len(rows), 0))
            for x, w in rows:
                fh.write(struct.pack("<dd", x, w))

    def setUp(self):
        # Keep scratch files inside the workspace: the platform default
        # temp location may be unavailable in restricted sandboxes.
        scratch = ROOT / "tmp_tests"
        scratch.mkdir(exist_ok=True)
        self.temp = tempfile.mkdtemp(dir=str(scratch))
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for child in Path(self.temp).iterdir():
            child.unlink()
        os.rmdir(self.temp)
        try:
            (ROOT / "tmp_tests").rmdir()
        except OSError:
            pass

    def test_file_matches_memory_for_every_shard_size(self):
        rows = [(-7.5, 0.5), (-2.0, 1.25), (0.0, 2.0), (1.5, 1.0),
                (3.25, 1.75), (8.0, 0.4), (12.0, 0.1), (100.0, 0.0)]
        memory = audit(flat(rows))
        path = Path(self.temp) / "rows.bin"
        self._write(path, rows)
        for shard in (1, 2, 5, 4096):
            self.assertEqual(audit_file(path, shard_rows=shard), memory)

    def test_corrupt_files_are_rejected(self):
        rows = [(1.0, 1.0), (2.0, 1.0)]
        path = Path(self.temp) / "rows.bin"
        self._write(path, rows)
        raw = bytearray(path.read_bytes())
        raw[0] = ord("X")
        bad = Path(self.temp) / "magic.bin"
        bad.write_bytes(bytes(raw))
        with self.assertRaises(ValueError):
            audit_file(bad)
        short = Path(self.temp) / "short.bin"
        short.write_bytes(path.read_bytes()[:-8])
        with self.assertRaises(ValueError):
            audit_file(short)
        trailing = Path(self.temp) / "trail.bin"
        trailing.write_bytes(path.read_bytes() + b"\0" * 8)
        with self.assertRaises(ValueError):
            audit_file(trailing)
        reserved = Path(self.temp) / "reserved.bin"
        reserved.write_bytes(
            struct.pack("<8sQQ", MAGIC, len(rows), 1) +
            path.read_bytes()[24:])
        with self.assertRaises(ValueError):
            audit_file(reserved)

    def test_cli_reports_json_error_and_exit_one(self):
        import contextlib
        import io
        import mstat
        old_argv = sys.argv
        buf = io.StringIO()
        try:
            sys.argv = ["mstat.py", "audit",
                        str(ROOT / "examples" / "constant.bin"),
                        "--huber-k", "0"]
            with contextlib.redirect_stdout(buf):
                code = mstat.main()
        finally:
            sys.argv = old_argv
        self.assertEqual(code, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("error", payload)

    def test_cli_success_outputs_json_ok(self):
        import contextlib
        import io
        import mstat
        old_argv = sys.argv
        buf = io.StringIO()
        try:
            sys.argv = ["mstat.py", "audit",
                        str(ROOT / "examples" / "readings.bin")]
            with contextlib.redirect_stdout(buf):
                code = mstat.main()
        finally:
            sys.argv = old_argv
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual((payload["n"], payload["positive"]), (4, 3))


class ExtremeRatios(unittest.TestCase):
    def test_extreme_weight_ratios_remain_stable(self):
        rows = [(-5.0, 1.0e300), (0.0, 2.5e300), (5.0, 1.0e-300),
                (9.0, 1.5e300)]
        r = audit(flat(rows))
        self.assertEqual(r["median"], 0.0)
        self.assertTrue(math.isfinite(r["mad"]))
        self.assertTrue(math.isfinite(r["huber_location"]))
        self.assertTrue(math.isfinite(r["huber_scale"]))
        self.assertTrue(math.isfinite(r["tukey_location"]))
        self.assertTrue(math.isfinite(r["tukey_scale"]))
        self.assertTrue(math.isfinite(r["standard_deviation_ratio"]))
        again = audit(flat([(x, w * 1.0e-150) for x, w in rows]))
        for name in FIELDS:
            if again[name] is not None:
                self.assertAlmostEqual(again[name], r[name], places=10)


def reference_weighted_median(pairs):
    """Independent reference: sort distinct values, walk cumulative
    probability and apply the same half-split midpoint convention."""
    agg = {}
    total = sum(w for _, w in pairs)
    for x, w in pairs:
        agg[x] = agg.get(x, 0.0) + w
    items = sorted(agg.items())
    eps = 2.220446049250313080847263336181640625e-16
    tol = 4.0 * eps
    cum = 0.0
    for j, (x, w) in enumerate(items):
        prev = cum
        cum += w / total
        if cum + tol < 0.5:
            continue
        if abs(cum - 0.5) <= tol and j + 1 < len(items):
            return 0.5 * (x + items[j + 1][0])
        if j > 0 and abs(prev - 0.5) <= tol:
            return 0.5 * (items[j - 1][0] + x)
        return x
    return items[-1][0]


def reference_mad(pairs):
    m = reference_weighted_median(pairs)
    dist = [(abs(x - m), w) for x, w in pairs]
    return reference_weighted_median(dist)


class RandomizedProperties(unittest.TestCase):
    def test_median_and_mad_match_reference_and_affine_rules(self):
        import random
        rng = random.Random(20261210)
        for trial in range(200):
            n = rng.randrange(1, 40)
            rows = []
            for _ in range(n):
                x = rng.choice([-3.0, -1.0, 0.0, 1.0, 1.0, 2.0, 5.0, 9.0])
                w = rng.choice([0.0, 0.25, 0.5, 1.0, 1.5, 3.0, 10.0])
                rows.append((x + rng.gauss(0.0, 0.01), w))
            if not any(w > 0 for _, w in rows):
                rows[0] = (1.0, 1.0)
            ref_median = reference_weighted_median(
                [(x, w) for x, w in rows if w > 0])
            ref_mad = reference_mad([(x, w) for x, w in rows if w > 0])
            got = audit(flat(rows))
            close(self, got["median"], ref_median, rel=1e-12)
            close(self, got["mad"], ref_mad, rel=1e-12)

            shift = rng.choice([0.0, 1.0e9, -1.0e6])
            scale = rng.choice([1.0, -1.0, 7.5, -0.25, 1.0e4])
            factor = rng.choice([1.0, 1.0e8, 1.0e-8, 3.3])
            transformed = [(x * scale + shift, w * factor) for x, w in rows]
            r2 = audit(flat(transformed))
            for name in LOCATION:
                close(self, r2[name], got[name] * scale + shift, rel=1e-6)
            for name in SCALE:
                close(self, r2[name], got[name] * abs(scale), rel=1e-5)
            for name in DIMENSIONLESS:
                if got[name] is not None and r2[name] is not None:
                    close(self, r2[name], got[name], rel=1e-6)

            shuffled = rows[:]
            rng.shuffle(shuffled)
            self.assertEqual(audit(flat(shuffled))["median"], got["median"])
            self.assertEqual(audit(flat(shuffled))["mad"], got["mad"])


if __name__ == "__main__":
    unittest.main()
