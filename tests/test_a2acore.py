"""Basic unit tests for a2acore."""
import json
import unittest
from pathlib import Path

from a2acore import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicA2ACoreTest(unittest.TestCase):
    def test_basic_task_and_artifact(self):
        case = json.loads((ROOT / "fixtures/basic_a2a.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["state"], "submitted")
        self.assertEqual(r[1]["state"], "working")
        self.assertEqual(r[2]["parts"][0]["text"], "summary ready")
        self.assertEqual(r[3]["state"], "completed")
        self.assertEqual(r[4]["total_tasks"], 1)

    def test_basic_agent_card_route(self):
        case = json.loads((ROOT / "fixtures/basic_a2a.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        route_res = report["results"][5]
        self.assertEqual(route_res["selected"], "agent-writer")
        self.assertEqual(route_res["matched_skills"], ["summarize"])


if __name__ == "__main__":
    unittest.main()
