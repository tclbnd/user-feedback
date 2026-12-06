import json
import unittest
from pathlib import Path

from runthread import RunThreadError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicRunThreadTest(unittest.TestCase):
    def test_tool_round_and_completion(self):
        rep = load("basic_runthread.json")
        self.assertEqual([r["status"] for r in rep["results"][1:8]],
                         ["queued", "in_progress", "in_progress", "requires_action", "in_progress", "in_progress", "completed"])
        self.assertEqual([s["status"] for s in rep["steps"]], ["completed"] * 3)
        self.assertEqual(rep["threads"][0]["messages"], ["msg_u1", "msg_a1", "msg_a2", "msg_u2"])

    def test_rejections_keep_state(self):
        rep = load("basic_runthread.json")
        self.assertEqual([r["error_code"] for r in rep["results"][10:]],
                         ["ACTIVE_RUN_EXISTS", None, None, "INVALID_TRANSITION", "RUN_NOT_FOUND"])
        self.assertEqual([r["run_id"] for r in rep["runs"]], ["run_a1", "run_b1"])
        self.assertEqual(rep["runs"][1]["ended_at"], 12)

    def test_time_must_not_go_backwards(self):
        with self.assertRaises(RunThreadError):
            evaluate_case({"name": "t", "events": [
                {"type": "create_run", "now": 5, "thread_id": "t", "run_id": "r"},
                {"type": "start", "now": 4, "run_id": "r"},
            ]})


if __name__ == "__main__":
    unittest.main()
