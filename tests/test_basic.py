import json
import math
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "loghmm"


class BasicTests(unittest.TestCase):
    def test_sample_case(self):
        proc = subprocess.run([str(BIN), "run", str(ROOT / "examples/session.case")],
                              capture_output=True, text=True, check=True)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["sequences"]), 3)
        for seq in data["sequences"]:
            self.assertAlmostEqual(seq["forward"], seq["backward"], places=10)
            self.assertTrue(math.isfinite(seq["path_log"]))
            for row in seq["posterior"]:
                self.assertAlmostEqual(sum(row), 1.0, places=10)
        hist = data["fit"]["history"]
        self.assertEqual(len(hist), 4)
        self.assertGreater(hist[-1], hist[0])

    def test_usage_exit_code(self):
        proc = subprocess.run([str(BIN)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
