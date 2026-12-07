import json
import subprocess
import sys
import unittest
from pathlib import Path

from modelmerge import evaluate

ROOT = Path(__file__).resolve().parents[1]


class PrototypeTest(unittest.TestCase):
    def test_usage_error(self):
        out = subprocess.run([sys.executable, "-B", "modelmerge_check.py"], cwd=ROOT, capture_output=True)
        self.assertEqual(out.returncode, 2)

    def test_basic_fixture_merges_every_job(self):
        out = evaluate(json.loads((ROOT / "fixtures" / "basic_modelmerge.json").read_text(encoding="utf-8")))
        self.assertEqual((out["ok"], out["failed"]), (4, 0))

    def test_weighted_task_vectors(self):
        job = {"id": "j", "method": "linear", "base": {"w": [1, 1]},
               "models": [{"name": "a", "weight": 2, "params": {"w": [2, 1]}},
                          {"name": "b", "weight": 1, "params": {"w": [1, 3]}}]}
        row = evaluate({"jobs": [job]})["jobs"][0]
        self.assertEqual(row["params"]["w"], [3.0, 3.0])
        self.assertEqual(row["contrib"], {"a": 0.5, "b": 0.5})


if __name__ == "__main__":
    unittest.main()
