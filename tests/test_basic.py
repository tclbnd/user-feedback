import json
import math
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CalstatTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "samples.bin"

    def evaluate(self, rows, *extra):
        self.path.write_bytes(b"".join(struct.pack("<did", *row) for row in rows))
        command = [sys.executable, "-B", "calstat.py", "eval", str(self.path), *extra]
        result = subprocess.run(command, text=True, capture_output=True)
        return result.returncode, json.loads(result.stdout)

    def test_separated_predictions(self):
        z = math.log(3)
        code, result = self.evaluate([(-z, 0, 2), (z, 1, 2)], "--bins", "2")
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["rows"], 2)
        self.assertAlmostEqual(result["brier"], 0.0625)
        self.assertAlmostEqual(result["log_loss"], -math.log(0.75))
        self.assertAlmostEqual(result["ece_width"], 0.25)
        self.assertAlmostEqual(result["ece_frequency"], 0.25)
        self.assertEqual((result["roc_auc"], result["pr_auc"]), (1, 1))

    def test_probability_floor(self):
        code, result = self.evaluate([(math.log(7), 0, 2)], "--eps", "0.25")
        self.assertEqual(code, 0)
        self.assertAlmostEqual(result["log_loss"], math.log(4))
        self.assertIsNone(result["roc_auc"])
        self.assertIsNone(result["pr_auc"])

    def test_zero_weight_rows(self):
        code, result = self.evaluate([(-1, 0, 0), (0, 1, 2)], "--bins", "1")
        self.assertEqual(code, 0)
        self.assertEqual(result["rows"], 2)
        self.assertAlmostEqual(result["brier"], 0.25)
        self.assertEqual(result["pr_auc"], 1)

    def test_invalid_label(self):
        code, result = self.evaluate([(1, 2, 1)])
        self.assertEqual(code, 1)
        self.assertEqual(result, {"ok": False, "error": "ERR_FORMAT"})

    def test_bucket_count(self):
        code, result = self.evaluate([(0, 0, 1), (1, 1, 1)], "--bins", "32")
        self.assertEqual(code, 0)
        self.assertEqual(result["bins"], 32)

    def test_256_bins_supported(self):
        z = math.log(3)
        code, result = self.evaluate(
            [(-z, 0, 1.0), (z, 1, 1.0)], "--bins", "256"
        )
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["bins"], 256)
        self.assertAlmostEqual(result["ece_width"], 0.25, places=12)

    def test_bin_cap_still_reported(self):
        self.path.write_bytes(struct.pack("<did", 0.0, 0, 1.0))
        command = [
            sys.executable, "-B", "calstat.py", "eval", str(self.path),
            "--bins", "65537",
        ]
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout),
                         {"ok": False, "error": "ERR_BIN_CAP"})

    def test_shard_count_does_not_change_metrics(self):
        rows = [
            (-2.0, 0, 1.0), (-1.0, 0, 2.0), (-1.0, 1, 1.0),
            (0.0, 0, 1.5), (0.0, 1, 2.5), (1.0, 1, 1.0),
            (2.0, 1, 3.0), (2.0, 0, 0.5), (3.0, 1, 1.0),
        ]
        _, baseline = self.evaluate(rows, "--bins", "16", "--shards", "1")
        keys = ("brier", "log_loss", "ece_width", "ece_frequency",
                "roc_auc", "pr_auc")
        for shards in (2, 3, 8, 64, 1000):
            with self.subTest(shards=shards):
                _, result = self.evaluate(
                    rows, "--bins", "16", "--shards", str(shards)
                )
                self.assertEqual(result["shards"], shards)
                for key in keys:
                    self.assertEqual(result[key], baseline[key])

    def test_tied_scores_are_order_independent(self):
        rows = [
            (0.0, 1, 1.0), (0.0, 0, 1.0),
            (0.0, 1, 2.0), (0.0, 0, 2.0),
        ]
        _, expected = self.evaluate(rows, "--bins", "4")
        self.assertAlmostEqual(expected["roc_auc"], 0.5, places=12)
        self.assertAlmostEqual(expected["pr_auc"], 0.75, places=12)

        rng = random.Random(20261209)
        for _ in range(8):
            shuffled = rows[:]
            rng.shuffle(shuffled)
            _, result = self.evaluate(shuffled, "--bins", "4")
            for key in ("brier", "log_loss", "ece_width", "ece_frequency",
                        "roc_auc", "pr_auc"):
                self.assertAlmostEqual(result[key], expected[key], places=12)

    def test_affine_transform_preserves_ranking_areas(self):
        rows = [
            (-2.0, 0, 1.0), (-1.0, 0, 2.0), (-1.0, 1, 1.0),
            (0.0, 0, 1.5), (0.0, 1, 2.5), (1.0, 1, 1.0),
            (2.0, 1, 3.0), (2.0, 0, 0.5), (3.0, 1, 1.0),
        ]
        _, baseline = self.evaluate(rows, "--bins", "8")
        transforms = (
            lambda score: score + 12.5,
            lambda score: score * 9.0,
            lambda score: 3.0 * score - 2.0,
        )
        for transform in transforms:
            transformed = [(transform(score), label, weight)
                           for score, label, weight in rows]
            _, result = self.evaluate(transformed, "--bins", "8")
            self.assertAlmostEqual(result["roc_auc"],
                                   baseline["roc_auc"], places=12)
            self.assertAlmostEqual(result["pr_auc"],
                                   baseline["pr_auc"], places=12)

    def test_weight_unit_scaling_is_invariant(self):
        rows = [
            (-1.5, 0, 0.25), (-0.5, 1, 1.25),
            (0.25, 0, 2.5), (0.75, 1, 0.125),
            (2.0, 1, 3.0), (2.0, 0, 0.5),
        ]
        _, baseline = self.evaluate(rows, "--bins", "5")
        for factor in (1.0e9, 1.0e-9):
            scaled = [(score, label, weight * factor)
                      for score, label, weight in rows]
            _, result = self.evaluate(scaled, "--bins", "5")
            self.assertEqual(result["rows"], baseline["rows"])
            for key in ("brier", "log_loss", "ece_width", "ece_frequency",
                        "roc_auc", "pr_auc"):
                self.assertAlmostEqual(
                    result[key], baseline[key], delta=1.0e-11
                )

    def test_extreme_scores_have_finite_loss(self):
        rows = [
            (500.0, 0, 1.0), (-500.0, 1, 1.0),
            (1000.0, 1, 1.0), (-1000.0, 0, 1.0),
            (1.0e308, 1, 1.0), (-1.0e308, 0, 1.0),
        ]
        _, result = self.evaluate(rows, "--bins", "4")
        self.assertIsNotNone(result["log_loss"])
        self.assertTrue(math.isfinite(result["log_loss"]))
        self.assertAlmostEqual(result["log_loss"], 500.0 / 3.0, places=10)

        _, wrong_extreme = self.evaluate(
            [(500.0, 0, 1.0)], "--bins", "1"
        )
        self.assertTrue(math.isfinite(wrong_extreme["log_loss"]))
        self.assertAlmostEqual(wrong_extreme["log_loss"], 500.0, places=10)

    def test_empty_file_is_weight_error(self):
        self.path.write_bytes(b"")
        command = [sys.executable, "-B", "calstat.py", "eval", str(self.path)]
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout),
                         {"ok": False, "error": "ERR_WEIGHT"})


if __name__ == "__main__":
    unittest.main()
