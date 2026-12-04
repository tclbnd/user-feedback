import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestNdcgmapBaseline(unittest.TestCase):
    def test_basic_ranking(self):
        proc = subprocess.run(
            [sys.executable, "-B", "ndcgmap_check.py", "fixtures/basic_ndcgmap.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["macro"]["ndcg"], 1.0)
        self.assertEqual(r0["macro"]["precision"], 1.0)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "ndcgmap_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
