import json
import unittest
from pathlib import Path

from replaywf import args_hash, evaluate_case, replay

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicReplayTest(unittest.TestCase):
    def test_basic_fixture(self):
        res = load("basic_replaywf.json")["results"]
        self.assertEqual((res[0]["status"], res[0]["matched"]), ("completed", 3))
        self.assertEqual(res[1]["detail"], {"kind": "ARGS", "event_id": 3, "step": "0"})
        self.assertEqual([c["cmd"] for c in res[2]["new_commands"]], ["StartTimer", "CompleteWorkflow"])

    def test_hash_is_stable(self):
        self.assertEqual(args_hash({"a": 1}), args_hash({"a": 1}))
        self.assertEqual(len(args_hash(None)), 16)

    def test_hash_sorts_object_keys(self):
        # README: canonical JSON is key-sorted, so key order must not affect replay.
        self.assertEqual(args_hash({"sku": "x", "qty": 2}), args_hash({"qty": 2, "sku": "x"}))


class StrictReplayTest(unittest.TestCase):
    """Regression scenarios that block old orders from continuing on the new code."""

    def test_strict_fixture(self):
        res = load("strict_replaywf.json")["results"]

        # 0: equal arguments written in a different key order still replay.
        self.assertEqual(res[0]["status"], "completed")
        self.assertEqual(res[0]["matched"], 2)
        self.assertEqual(res[0]["new_commands"], [])

        # 1: an old history without the marker must use the Temporal default version -1,
        #    not the latest version, so the workflow takes the pre-change branch.
        self.assertTrue(res[1]["ok"])
        self.assertEqual(res[1]["versions"], {"notify-v2": -1})
        self.assertEqual(res[1]["matched"], 2)

        # 2: if -1 is outside [min, max] the old order cannot run on this code.
        self.assertEqual(
            res[2]["detail"],
            {"kind": "VERSION", "event_id": None, "step": "0"},
        )
        self.assertEqual(res[2]["error_code"], "UNSUPPORTED_VERSION")

        # 3: repeated GetVersion for one change_id reuses the recorded version;
        #    the second call must not expect another MarkerRecorded event.
        self.assertEqual(res[3]["status"], "completed")
        self.assertEqual(res[3]["versions"], {"fee": 2})
        self.assertEqual(res[3]["matched"], 4)

        # 4: a signal is delivered at the first WorkflowTaskCompleted after it,
        #    not at the signal event itself. A command event that history recorded
        #    before that boundary cannot be skipped: the fork is reported there.
        self.assertEqual(
            res[4]["detail"],
            {"kind": "UNMATCHED_EVENT", "event_id": 5, "step": "1"},
        )

        # 5: no events may follow a terminal event.
        self.assertEqual(
            res[5]["detail"],
            {"kind": "AFTER_CLOSE", "event_id": 6, "step": None},
        )
        self.assertEqual(res[5]["error_code"], "CORRUPTED_HISTORY")

        # 6: on the same delivery boundary cancellation wins over the signal,
        #    so the workflow runs on_cancel instead of the normal branch.
        self.assertEqual(res[6]["status"], "completed")
        self.assertEqual(res[6]["matched"], 3)

    def test_old_history_defaults_to_minus_one_without_skipping_events(self):
        events = [
            {"id": 1, "type": "WorkflowStarted"},
            {"id": 2, "type": "WorkflowTaskCompleted"},
            {"id": 3, "type": "ActivityScheduled", "activity_id": "old",
             "activity_type": "notify", "input": {}},
            {"id": 4, "type": "WorkflowTaskCompleted"},
            {"id": 5, "type": "WorkflowCompleted", "result": None},
        ]
        workflow = [
            {"cmd": "GetVersion", "change_id": "notify-v2", "min": -1, "max": 1,
             "branches": {"-1": [{"cmd": "ScheduleActivity", "activity_id": "old",
                                  "activity_type": "notify", "input": {}}]}},
            {"cmd": "CompleteWorkflow", "result": None},
        ]
        body = replay(events, workflow)
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["versions"], {"notify-v2": -1})
        self.assertEqual(body["new_commands"], [])

    def test_new_execution_records_one_marker_per_change(self):
        events = [{"id": 1, "type": "WorkflowStarted"},
                  {"id": 2, "type": "WorkflowTaskCompleted"}]
        workflow = [
            {"cmd": "GetVersion", "change_id": "a", "min": -1, "max": 3, "branches": {}},
            {"cmd": "GetVersion", "change_id": "a", "min": -1, "max": 3, "branches": {}},
            {"cmd": "CompleteWorkflow", "result": None},
        ]
        body = replay(events, workflow)
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["versions"], {"a": 3})
        self.assertEqual([c["cmd"] for c in body["new_commands"]],
                         ["RecordMarker", "CompleteWorkflow"])
        self.assertEqual(body["new_commands"][0]["args_hash"], args_hash(3))

