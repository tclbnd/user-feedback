import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kvcacheh2o import run  # noqa: E402


class Replay(unittest.TestCase):
    def test_basic_fixture(self):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "kvcacheh2o_check.py"),
                               str(ROOT / "fixtures" / "basic_kvcacheh2o.json")], capture_output=True, text=True)
        rep = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(rep["final"][0]["retained"], [0, 1, 2, 3])

    def test_usage_error(self):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "kvcacheh2o_check.py")], capture_output=True)
        self.assertEqual(proc.returncode, 2)

    def test_missing_field(self):
        self.assertEqual(run({"num_heads": 1}), {"valid": False, "error": "INVALID_FIXTURE"})


if __name__ == "__main__":
    unittest.main()
