import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PreviewTests(unittest.TestCase):
    def test_example(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mustachex_check.py", "fixtures/basic_mustachex.json"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(proc.stdout), {"output": "预约人：许 &amp; 罗\n备注：<em>靠窗</em>\n"})

    def test_missing_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mustachex_check.py", "fixtures/absent.json", "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "BAD_FIXTURE"})
