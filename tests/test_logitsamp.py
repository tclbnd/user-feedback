import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestLogitsampBaseline(unittest.TestCase):
    def test_basic_topk(self):
        proc = subprocess.run(
            [sys.executable, "-B", "logitsamp_check.py", "fixtures/basic_logitsamp.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        cands = rep["results"][0]["candidates"]
        self.assertEqual([c["token_id"] for c in cands], [0, 1])

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "logitsamp_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
