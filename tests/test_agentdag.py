"""Basic unit tests for agentdag."""
import json
import unittest
from pathlib import Path

from agentdag import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicAgentDagTest(unittest.TestCase):
    def test_basic_linear_and_branch(self):
        case = json.loads((ROOT / "fixtures/basic_dag.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertEqual(r0["status"], "completed")
        self.assertEqual(r0["executed_order"], ["fetch", "score", "publish"])
        self.assertEqual(r0["final_state"]["published"], True)

    def test_basic_parallel_fanout(self):
        case = json.loads((ROOT / "fixtures/basic_dag.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["status"], "completed")
        self.assertEqual(r1["executed_order"], ["start", "branch_a", "branch_b", "merge"])
        self.assertEqual(r1["final_state"]["merged"], True)


if __name__ == "__main__":
    unittest.main()
