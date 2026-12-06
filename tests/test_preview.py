import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PreviewTests(unittest.TestCase):
    def test_example(self):
        proc = subprocess.run(
            [sys.executable, "-B", "colbertv2_check.py", "fixtures/basic_colbertv2.json"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        report = json.loads(proc.stdout)
        self.assertEqual(report["candidate_docs"], 1)
        self.assertEqual(report["results"], [{"doc_id": "aisle", "score": 1.0}])

    def test_missing_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "colbertv2_check.py", "fixtures/absent.json", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "BAD_FIXTURE"})
