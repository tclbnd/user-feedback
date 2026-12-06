import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-B", str(ROOT / "linucb_check.py")]
BASIC = ROOT / "fixtures" / "basic_linucb.json"


class PreviewTests(unittest.TestCase):
    def test_first_choice_and_observed_reward(self):
        result = subprocess.run([*COMMAND, str(BASIC)], check=True, capture_output=True, text=True)
        output = json.loads(result.stdout)
        self.assertEqual(output["steps"][0]["arm_id"], "route-a")
        self.assertEqual(output["steps"][0]["scores"], {"route-a": 1, "route-b": 0.5})
        self.assertEqual(output["feedback_count"], 1)
        self.assertEqual(output["mean_reward"], 0.75)

    def test_json_flag_produces_same_replay(self):
        default = subprocess.check_output([*COMMAND, str(BASIC)])
        flagged = subprocess.check_output([*COMMAND, "--json", str(BASIC)])
        self.assertEqual(json.loads(default), json.loads(flagged))
