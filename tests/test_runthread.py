import json
import unittest
from pathlib import Path

from runthread import RunThreadError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def submit(now, run_id, pairs):
    return {"type": "submit_tool_outputs", "now": now, "run_id": run_id,
            "tool_outputs": [{"tool_call_id": call_id, "output": output} for call_id, output in pairs]}


def tool_round_doc():
    """One query fans out to order and logistics tools; outputs arrive separately."""
    return {"name": "tool_round", "events": [
        {"type": "create_message", "now": 0, "thread_id": "thread_c", "message_id": "msg_u1"},
        {"type": "create_run", "now": 1, "thread_id": "thread_c", "run_id": "run_c1", "expires_in": 600},
        {"type": "start", "now": 2, "run_id": "run_c1"},
        {"type": "assistant_message", "now": 3, "run_id": "run_c1", "message_id": "msg_a1"},
        {"type": "require_action", "now": 4, "run_id": "run_c1",
         "tool_call_ids": ["call_order", "call_logistics"]},
        # Only the order tool reports back; logistics is still running.
        submit(5, "run_c1", [("call_order", '{"status":"shipped"}')]),
        # The agent must not answer yet: the full tool round only resumes here.
        submit(6, "run_c1", [("call_order", '{"status":"shipped"}'),
                             ("call_logistics", '{"node":"in_transit"}')]),
        {"type": "assistant_message", "now": 7, "run_id": "run_c1", "message_id": "msg_a2"},
        {"type": "complete", "now": 8, "run_id": "run_c1"},
    ]}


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


class ToolRoundReplayTest(unittest.TestCase):
    def test_partial_tool_outputs_keep_run_waiting(self):
        rep = evaluate_case(tool_round_doc())
        results = rep["results"]
        self.assertEqual([r["status"] for r in results],
                         [None, "queued", "in_progress", "in_progress", "requires_action",
                          "requires_action", "in_progress", "in_progress", "completed"])
        partial, resumed = results[5], results[6]
        self.assertFalse(partial["ok"])
        self.assertEqual(partial["error_code"], "MISSING_TOOL_OUTPUT")
        self.assertTrue(resumed["ok"])
        self.assertIsNone(resumed["error_code"])

        run = rep["runs"][0]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["ended_at"], 8)
        self.assertEqual(run["pending_tool_calls"], [])

        tool_step = next(step for step in rep["steps"] if step["type"] == "tool_calls")
        self.assertEqual(tool_step["step_id"], "run_c1/step_2")
        self.assertEqual(tool_step["status"], "completed")
        self.assertEqual(tool_step["tool_call_ids"], ["call_order", "call_logistics"])
        self.assertEqual([step["message_id"] for step in rep["steps"]], ["msg_a1", None, "msg_a2"])
        self.assertEqual(rep["threads"][0]["messages"], ["msg_u1", "msg_a1", "msg_a2"])

    def test_waiting_round_is_pinned_while_outputs_are_in_flight(self):
        # Truncate the joint-debug record right after only the order tool reported back.
        waiting_doc = {"name": "waiting", "events": tool_round_doc()["events"][:6]}
        rep = evaluate_case(waiting_doc)
        run = rep["runs"][0]
        partial_result = rep["results"][5]
        self.assertEqual(partial_result["status"], "requires_action")
        self.assertEqual(partial_result["error_code"], "MISSING_TOOL_OUTPUT")
        self.assertEqual(partial_result["run_id"], run["run_id"])
        self.assertEqual(run["status"], "requires_action")
        self.assertEqual(run["pending_tool_calls"], ["call_order", "call_logistics"])
        self.assertIsNone(run["ended_at"])
        tool_step = rep["steps"][1]
        self.assertEqual(tool_step["step_id"], "run_c1/step_2")
        self.assertEqual(tool_step["status"], "in_progress")
        self.assertEqual(tool_step["tool_call_ids"], ["call_order", "call_logistics"])


class StrictContractTest(unittest.TestCase):
    def test_each_rejection_has_a_specific_error_code(self):
        rep = load("strict_runthread.json")
        self.assertEqual([r["error_code"] for r in rep["results"]],
                         [None, None, None, None, "THREAD_LOCKED", "UNKNOWN_TOOL_CALL",
                          "DUPLICATE_TOOL_OUTPUT", "RUN_EXPIRED", "ACTIVE_RUN_EXISTS",
                          "RUN_NOT_FOUND", "RUN_NOT_FOUND", "RUN_NOT_FOUND", "ACTIVE_RUN_EXISTS",
                          "RUN_NOT_FOUND", "THREAD_LOCKED"])

    def test_expired_run_parks_with_cancelled_tool_step(self):
        rep = load("strict_runthread.json")
        expired = rep["runs"][0]
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["ended_at"], 100)
        self.assertEqual(rep["steps"][0]["status"], "cancelled")
        self.assertEqual(rep["steps"][0]["tool_call_ids"], ["call_1", "call_2"])
        self.assertEqual(rep["threads"][0]["messages"], [])

    def test_unknown_and_duplicate_outputs_leave_pending_calls_untouched(self):
        rep = load("strict_runthread.json")
        for index in (5, 6):
            self.assertEqual(rep["results"][index]["status"], "requires_action")
        self.assertEqual(rep["results"][7]["status"], "expired")


class LifecycleTest(unittest.TestCase):
    def test_cancel_moves_through_cancelling_to_cancelled(self):
        rep = evaluate_case({"name": "cancel", "events": [
            {"type": "create_run", "now": 0, "thread_id": "t", "run_id": "r"},
            {"type": "start", "now": 1, "run_id": "r"},
            {"type": "require_action", "now": 2, "run_id": "r", "tool_call_ids": ["call_1"]},
            {"type": "cancel", "now": 3, "run_id": "r"},
            {"type": "cancel", "now": 4, "run_id": "r"},
        ]})
        self.assertEqual([r["status"] for r in rep["results"]],
                         ["queued", "in_progress", "requires_action", "cancelling", "cancelled"])
        run, tool_step = rep["runs"][0], rep["steps"][0]
        self.assertEqual(run["ended_at"], 4)
        self.assertEqual(run["pending_tool_calls"], [])
        self.assertEqual(tool_step["status"], "cancelled")

    def test_messages_are_locked_until_every_run_terminates(self):
        rep = evaluate_case({"name": "locked", "events": [
            {"type": "create_run", "now": 0, "thread_id": "t", "run_id": "r"},
            {"type": "start", "now": 1, "run_id": "r"},
            {"type": "create_message", "now": 2, "thread_id": "t", "message_id": "msg_u1"},
            {"type": "complete", "now": 3, "run_id": "r"},
            {"type": "create_message", "now": 4, "thread_id": "t", "message_id": "msg_u2"},
        ]})
        self.assertEqual(rep["results"][2]["error_code"], "THREAD_LOCKED")
        self.assertIsNone(rep["results"][4]["error_code"])
        self.assertEqual(rep["threads"][0]["messages"], ["msg_u2"])

    def test_run_completes_before_but_not_at_its_deadline(self):
        before = evaluate_case({"name": "before_deadline", "events": [
            {"type": "create_run", "now": 0, "thread_id": "t", "run_id": "r", "expires_in": 5},
            {"type": "start", "now": 1, "run_id": "r"},
            {"type": "complete", "now": 4, "run_id": "r"},
        ]})
        self.assertEqual(before["runs"][0]["status"], "completed")
        self.assertEqual(before["runs"][0]["ended_at"], 4)

        at_deadline = evaluate_case({"name": "at_deadline", "events": [
            {"type": "create_run", "now": 0, "thread_id": "t", "run_id": "r", "expires_in": 5},
            {"type": "start", "now": 1, "run_id": "r"},
            {"type": "complete", "now": 5, "run_id": "r"},
        ]})
        self.assertEqual(at_deadline["results"][2]["error_code"], "RUN_EXPIRED")
        self.assertEqual(at_deadline["runs"][0]["status"], "expired")
        self.assertEqual(at_deadline["runs"][0]["ended_at"], 5)


if __name__ == "__main__":
    unittest.main()
