import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "loghmm_asan"


class AsanTests(unittest.TestCase):
    def test_sample_under_asan(self):
        proc = subprocess.run([str(BIN), "run", str(ROOT / "examples/session.case")],
                              capture_output=True, text=True, check=True)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["sequences"]), 3)


if __name__ == "__main__":
    unittest.main()
