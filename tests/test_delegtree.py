import json
import unittest
from pathlib import Path

from delegtree import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicTreeTest(unittest.TestCase):
    def test_step_codes(self):
        rep = load("basic_delegtree.json")
        self.assertEqual([s["code"] for s in rep["steps"]][3:7],
                         [None, "INVALID_TRANSITION", "PARENT_NOT_RUNNING", None])
        self.assertEqual(rep["steps"][8]["changed"], [{"task": "plan", "state": "SUCCEEDED"},
                                                      {"task": "summarize", "state": "SUCCEEDED"}])

    def test_final_states_sorted(self):
        rep = load("basic_delegtree.json")
        self.assertEqual([t["id"] for t in rep["tasks"]], ["draft", "plan", "report", "search", "summarize"])
        self.assertTrue(all(t["state"] == "SUCCEEDED" for t in rep["tasks"]))
        self.assertEqual(rep["deadlocks"], 0)

    def test_unknown_parent_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "tasks": [{"id": "a", "parent": "zz"}], "events": [{"type": "start", "task": "a"}]})


if __name__ == "__main__":
    unittest.main()
