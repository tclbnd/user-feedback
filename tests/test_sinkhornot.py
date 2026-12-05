import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestSinkhornotBaseline(unittest.TestCase):
    def test_basic_balanced_ot(self):
        proc = subprocess.run(
            [sys.executable, "-B", "sinkhornot_check.py", "fixtures/basic_sinkhornot.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertAlmostEqual(r0["plan"][0][0], r0["plan"][1][1], places=4)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "sinkhornot_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
