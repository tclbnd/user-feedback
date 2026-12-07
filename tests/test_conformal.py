import json
import subprocess
import sys
import unittest
from pathlib import Path


class BasicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.check_output(
            [sys.executable, "-B", "conformal_check.py", "fixtures/basic_conformal.json"], cwd=root)
        cls.report = json.loads(result)

    def test_basic_intervals(self):
        self.assertEqual(self.report["predictions"], [[13, 15], [6, 8], [1, 3]])

    def test_labeled_coverage(self):
        self.assertEqual(self.report["empirical_coverage"], 0.5)
        self.assertEqual(self.report["group_coverage"], {"零售": 1, "团购": 0})
