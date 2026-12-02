"""Smoke tests for basic top-level state updates."""
import json
import unittest
from pathlib import Path
from jsonpatchai import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class TestPatchSmoke(unittest.TestCase):
    def test_applies_basic_update_fixture(self):
        case = json.loads((FIXTURES / "basic_update.json").read_text(encoding="utf-8"))
        out = evaluate_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(out["committed_count"], 2)
        self.assertEqual(out["rolled_back_count"], 0)
        self.assertEqual(out["final_state"], {"status": "running", "step": 2, "owner": "executor"})

    def test_rolls_back_missing_top_level_replace(self):
        out = evaluate_case({
            "name": "missing_key",
            "initial_state": {"a": 1},
            "transactions": [{"id": "t1", "mode": "json_patch", "patch": [{"op": "replace", "path": "/b", "value": 2}]}],
        })
        self.assertEqual(out["rolled_back_count"], 1)
        self.assertEqual(out["results"][0]["failed_step"], 0)
        self.assertEqual(out["final_state"], {"a": 1})


if __name__ == "__main__":
    unittest.main()
