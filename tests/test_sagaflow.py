import subprocess
import sys
import unittest
from pathlib import Path

from sagaflow import run_file

ROOT = Path(__file__).resolve().parents[1]


class OrderTests(unittest.TestCase):
    def test_order_completes(self):
        report = run_file(ROOT / "fixtures/basic_sagaflow.json")
        self.assertEqual(report["status"], "COMMITTED")
        self.assertEqual(report["pivot"], "charge")
        self.assertEqual([x["step"] for x in report["commands"]], ["stock", "charge", "ship"])

    def test_cli_requires_a_fixture(self):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "sagaflow_check.py")], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
