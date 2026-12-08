import json
import math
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


if __name__ == "__main__":
    unittest.main()
