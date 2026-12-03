"""Basic unit tests for evaljudge."""
import json
import unittest
from pathlib import Path

from evaljudge import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicEvalJudgeTest(unittest.TestCase):
    def test_basic_evaluate(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(len(r0["leaderboard"]), 2)
        self.assertEqual(r0["leaderboard"][0]["elo"], 1000.0)

    def test_basic_pair_audit(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["judge_stats"]["j1"]["consistency_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
