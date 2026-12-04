import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestWeralignBaseline(unittest.TestCase):
    def test_basic_fixture_cli(self):
        proc = subprocess.run(
            [sys.executable, "-B", "weralign_check.py", "fixtures/basic_weralign.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        res = data[0]["results"][0]
        self.assertEqual(res["counts"], {"H": 4, "S": 1, "D": 0, "I": 0})
        self.assertEqual(len(res["per_utterance"]), 2)
        self.assertEqual(res["per_utterance"][0]["error_rate"], 0.0)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "weralign_check.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
