import json
import subprocess
import sys
import unittest


class ReplayTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", "hllsketch_check.py", *args],
                              capture_output=True, text=True, timeout=5)

    def test_empty(self):
        result = self.run_cli("fixtures/empty.json")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["results"][0]["estimate"], 0.0)

    def test_missing_fixture(self):
        result = self.run_cli("--json", "missing.json")
        self.assertEqual((result.returncode, json.loads(result.stdout)),
                         (1, {"error": {"code": "BAD_FIXTURE"}}))
