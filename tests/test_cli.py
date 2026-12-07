import json
import subprocess
import sys
import unittest


class CliTests(unittest.TestCase):
    def test_basic_fixture(self):
        result = subprocess.check_output([sys.executable, "-B", "fluentl10n_check.py",
                                          "fixtures/basic_fluentl10n.json"], text=True)
        report = json.loads(result)
        self.assertEqual(report["results"][0]["value"], "Hello, Ada!")

    def test_requires_fixture(self):
        result = subprocess.run([sys.executable, "-B", "fluentl10n_check.py"], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"usage:", result.stderr)
