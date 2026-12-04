import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestTarhdrBaseline(unittest.TestCase):
    def test_basic_archive(self):
        proc = subprocess.run(
            [sys.executable, "-B", "tarhdr_check.py", "fixtures/basic_tarhdr.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(len(r0["entries"]), 1)
        self.assertEqual(r0["entries"][0]["path"], "hello.txt")
        self.assertEqual(r0["entries"][0]["size"], 5)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "tarhdr_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
