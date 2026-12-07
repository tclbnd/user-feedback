import json
import subprocess
import sys
import unittest
from pathlib import Path

from qiniuplift import evaluate

ROOT = Path(__file__).resolve().parents[1]


class ReportTest(unittest.TestCase):
    def test_fixture_counts(self):
        doc = json.loads((ROOT / "fixtures/campaign.json").read_text(encoding="utf-8"))
        result = evaluate(doc)
        self.assertEqual((result["n"], result["n_treatment"], result["n_control"]), (8, 3, 5))
        self.assertEqual(result["curve"][0]["size"], 0)

    def test_cli_output(self):
        proc = subprocess.run([sys.executable, "-B", "qiniuplift_check.py", "fixtures/ties.json"],
                              cwd=ROOT, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(proc.stdout)["n"], 6)
