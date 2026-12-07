import json
import subprocess
import sys
import unittest


class CliTests(unittest.TestCase):
    def test_zero_samples(self):
        result = subprocess.check_output(
            [sys.executable, "-B", "ddsketch_check.py", "fixtures/basic_ddsketch.json"],
            text=True,
        )
        report = json.loads(result)
        self.assertEqual(report["count"], 2)
        self.assertEqual(report["quantiles"], [0, 0, 0])

    def test_missing_fixture(self):
        result = subprocess.run(
            [sys.executable, "-B", "ddsketch_check.py", "missing.json"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {"error": {"code": "BAD_FIXTURE"}})
