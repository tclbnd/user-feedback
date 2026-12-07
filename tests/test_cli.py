import json
import subprocess
import sys
import unittest


class CliTests(unittest.TestCase):
    def test_basic_fixture(self):
        result = subprocess.check_output([sys.executable, "-B", "driftmon_check.py",
                                          "fixtures/basic_driftmon.json"], text=True)
        report = json.loads(result)
        self.assertEqual(report, {"events": [], "length": 4, "mean": 0.25})

    def test_requires_fixture(self):
        result = subprocess.run([sys.executable, "-B", "driftmon_check.py"], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"usage:", result.stderr)
