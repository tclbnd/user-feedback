import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scxmlrun_check.py"
BASIC = ROOT / "fixtures/basic_scxmlrun.json"
STRICT = ROOT / "fixtures/strict_scxmlrun.json"

sys.path.insert(0, str(ROOT))

from scxmlrun.engine import replay


class BasicCliTests(unittest.TestCase):
    def call(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ENTRY), *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=5,
        )

    def test_sample(self):
        proc = self.call(BASIC)
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["steps"][0], {"event": None, "active": ["inbox"]})
        self.assertEqual(payload["steps"][-1], {"event": "close", "active": ["closed"]})
        self.assertEqual(payload["trace"][-1], "归档完成")

    def test_json_option(self):
        default = self.call(BASIC)
        explicit = self.call("--json", BASIC)
        self.assertEqual((explicit.returncode, explicit.stdout), (0, default.stdout))

    def test_usage(self):
        self.assertEqual(self.call().returncode, 2)


class StrictCliTests(unittest.TestCase):
    def call(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ENTRY), *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=5,
        )

    def test_parallel_history_and_done_event(self):
        proc = self.call(STRICT)
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["steps"], [
            {"event": None, "active": ["desk"]},
            {"event": "open", "active": ["invoice", "packing"]},
            {"event": "bill", "active": ["charged", "packing"]},
            {"event": "suspend", "active": ["suspended"]},
            {"event": "resume", "active": ["charged", "packing"]},
            {"event": "ship", "active": ["closed"]},
        ])
        self.assertEqual(payload["trace"], [
            "开单",
            "离开发票队列", "记账完成",
            "退出装箱", "关闭并行通道", "离开调度", "暂存进度",
            "开单", "记账完成",
            "退出装箱", "成功发货",
            "关闭并行通道", "离开调度", "确认双线结案", "关闭工单",
        ])


def machine(states, events, initial=None):
    fixture = {"states": states, "events": events}
    if initial is not None:
        fixture["initial"] = initial
    return fixture


class SemanticsTests(unittest.TestCase):
    def test_internal_transition_keeps_source_active(self):
        outer = {"id": "outer", "onEntry": ["进外层"], "onExit": ["出外层"],
                 "transitions": [{"event": "go", "target": "b",
                                  "type": "internal"}],
                 "states": [
                     {"id": "a", "onExit": ["出a"]},
                     {"id": "b", "onEntry": ["进b"]}]}
        report = replay(machine([outer], ["go"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["trace"], ["进外层", "出a", "进b"])
        self.assertEqual(report["steps"][-1]["active"], ["b"])

    def test_external_transition_reenters_source(self):
        outer = {"id": "outer", "onEntry": ["进外层"], "onExit": ["出外层"],
                 "transitions": [{"event": "go", "target": "b"}],
                 "states": [
                     {"id": "a", "onExit": ["出a"]},
                     {"id": "b", "onEntry": ["进b"]}]}
        report = replay(machine([outer], ["go"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["trace"], ["进外层", "出a", "出外层",
                                           "进外层", "进b"])

    def test_shallow_history_restores_child_with_default_initial(self):
        states = [
            {"id": "p", "transitions": [{"event": "leave", "target": "out"}],
             "states": [
                 {"id": "s1", "states": [
                     {"id": "s11",
                      "transitions": [{"event": "next", "target": "s12"}]},
                     {"id": "s12"}]},
                 {"id": "h", "type": "shallow",
                  "default": {"target": "s1", "actions": ["默认历史"]}}]},
            {"id": "out", "transitions": [{"event": "back", "target": "h"}]},
        ]
        report = replay(machine(states, ["next", "leave", "back"]))
        self.assertIsNone(report["error"])
        self.assertEqual([s["active"] for s in report["steps"]],
                         [["s11"], ["s12"], ["out"], ["s11"]])
        self.assertNotIn("默认历史", report["trace"])

    def test_deep_history_restores_atomic_descendants(self):
        states = [
            {"id": "p", "transitions": [{"event": "leave", "target": "out"}],
             "states": [
                 {"id": "s1", "states": [
                     {"id": "s11",
                      "transitions": [{"event": "next", "target": "s12"}]},
                     {"id": "s12"}]},
                 {"id": "h", "type": "deep", "default": {"target": "s1"}}]},
            {"id": "out", "transitions": [{"event": "back", "target": "h"}]},
        ]
        report = replay(machine(states, ["next", "leave", "back"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["steps"][-1]["active"], ["s12"])

    def test_history_default_runs_before_first_record(self):
        states = [
            {"id": "out", "transitions": [{"event": "back", "target": "h"}]},
            {"id": "p", "states": [
                {"id": "s1", "onEntry": ["进s1"]},
                {"id": "h", "type": "shallow",
                 "default": {"target": "s1", "actions": ["默认历史"]}}]},
        ]
        report = replay(machine(states, ["back"], initial="out"))
        self.assertIsNone(report["error"])
        self.assertEqual(report["trace"], ["默认历史", "进s1"])
        self.assertEqual(report["steps"][-1]["active"], ["s1"])

    def test_parallel_regions_advance_together(self):
        states = [
            {"id": "par", "type": "parallel", "states": [
                {"id": "r1", "states": [
                    {"id": "a1",
                     "transitions": [{"event": "e", "target": "b1"}]},
                    {"id": "b1"}]},
                {"id": "r2", "states": [
                    {"id": "a2",
                     "transitions": [{"event": "e", "target": "b2"}]},
                    {"id": "b2"}]}]},
        ]
        report = replay(machine(states, ["e"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["steps"][-1]["active"], ["b1", "b2"])

    def test_descendant_transition_preempts_ancestor(self):
        states = [
            {"id": "outer",
             "transitions": [{"event": "e", "target": "y",
                              "actions": ["外层"]}],
             "states": [
                 {"id": "inner",
                  "transitions": [{"event": "e", "target": "x",
                                   "actions": ["内层"]}]}]},
            {"id": "x"},
            {"id": "y"},
        ]
        report = replay(machine(states, ["e"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["steps"][-1]["active"], ["x"])
        self.assertEqual(report["trace"], ["内层"])

    def test_in_condition_guards_transition(self):
        states = [
            {"id": "par", "type": "parallel", "states": [
                {"id": "r1", "states": [
                    {"id": "a1",
                     "transitions": [{"event": "go", "target": "b1"}]},
                    {"id": "b1"}]},
                {"id": "r2", "states": [
                    {"id": "a2", "transitions": [
                        {"event": "go", "target": "b2", "in": "b1"}]},
                    {"id": "b2"}]}]},
        ]
        report = replay(machine(states, ["go", "go"]))
        self.assertIsNone(report["error"])
        self.assertEqual([s["active"] for s in report["steps"]],
                         [["a1", "a2"], ["b1", "a2"], ["b1", "b2"]])

    def test_raised_event_processed_in_same_macrostep(self):
        states = [
            {"id": "s1", "transitions": [
                {"event": "go", "target": "s2",
                 "actions": [{"raise": "next"}]}]},
            {"id": "s2",
             "transitions": [{"event": "next", "target": "s3"}]},
            {"id": "s3"},
        ]
        report = replay(machine(states, ["go"]))
        self.assertIsNone(report["error"])
        self.assertEqual([s["active"] for s in report["steps"]],
                         [["s1"], ["s3"]])

    def test_eventless_transition_stabilizes_before_snapshot(self):
        states = [
            {"id": "s1", "transitions": [{"target": "s2"}]},
            {"id": "s2"},
        ]
        report = replay(machine(states, []))
        self.assertIsNone(report["error"])
        self.assertEqual(report["steps"], [{"event": None, "active": ["s2"]}])

    def test_event_descriptors_prefix_and_wildcard(self):
        states = [
            {"id": "s1", "transitions": [
                {"event": "foo *", "target": "s2", "actions": ["匹配"]}]},
            {"id": "s2"},
        ]
        report = replay(machine(states, ["foo.bar"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["steps"][-1]["active"], ["s2"])
        self.assertEqual(report["trace"], ["匹配"])

    def test_done_event_of_compound(self):
        states = [
            {"id": "p", "transitions": [
                {"event": "done.state.p", "target": "end"}],
             "states": [
                 {"id": "w", "transitions": [{"event": "go", "target": "f"}]},
                 {"id": "f", "type": "final"}]},
            {"id": "end"},
        ]
        report = replay(machine(states, ["go"]))
        self.assertIsNone(report["error"])
        self.assertEqual(report["steps"][-1]["active"], ["end"])

    def test_top_level_final_stops_replay(self):
        states = [
            {"id": "s1",
             "transitions": [{"event": "go", "target": "fin"}]},
            {"id": "fin", "type": "final"},
        ]
        report = replay(machine(states, ["go", "ignored"]))
        self.assertIsNone(report["error"])
        self.assertEqual([s["event"] for s in report["steps"]], [None, "go"])


class ErrorTests(unittest.TestCase):
    def assert_error(self, fixture, code):
        self.assertEqual(replay(fixture),
                         {"steps": [], "trace": [], "error": code})

    def test_invalid_fixture(self):
        self.assert_error(["not", "a", "dict"], "INVALID_FIXTURE")
        self.assert_error({"states": {}, "events": []}, "INVALID_STATE")
        self.assert_error({"states": [{"id": "a"}], "events": "x"},
                          "INVALID_FIXTURE")

    def test_invalid_state(self):
        self.assert_error({"states": [{"id": "a", "type": "weird"}]},
                          "INVALID_STATE")
        self.assert_error({"states": [
            {"id": "a", "type": "final",
             "transitions": [{"event": "e", "target": "a"}]}]},
            "INVALID_STATE")
        self.assert_error({"states": [{"id": "a", "type": "compound"}]},
                          "INVALID_STATE")

    def test_duplicate_id(self):
        self.assert_error({"states": [{"id": "a"}, {"id": "a"}]},
                          "DUPLICATE_ID")

    def test_invalid_initial(self):
        self.assert_error({"states": [{"id": "a"}], "initial": "nope"},
                          "INVALID_INITIAL")
        self.assert_error({"states": [
            {"id": "p", "initial": "x",
             "states": [{"id": "c"}]}]}, "INVALID_INITIAL")

    def test_unknown_target(self):
        self.assert_error({"states": [
            {"id": "a",
             "transitions": [{"event": "e", "target": "nope"}]}]},
            "UNKNOWN_TARGET")

    def test_invalid_target_set(self):
        self.assert_error({"states": [
            {"id": "p", "states": [{"id": "c1"}, {"id": "c2"}]},
            {"id": "a", "transitions": [
                {"event": "e", "target": ["c1", "c2"]}]}]},
            "INVALID_TARGET_SET")
        self.assert_error({"states": [
            {"id": "p", "states": [{"id": "c"}]},
            {"id": "a", "transitions": [
                {"event": "e", "target": ["p", "c"]}]}]},
            "INVALID_TARGET_SET")

    def test_invalid_history(self):
        self.assert_error({"states": [
            {"id": "p", "states": [
                {"id": "c"},
                {"id": "h", "type": "deep"}]}]}, "INVALID_HISTORY")
        self.assert_error({"states": [
            {"id": "p", "states": [
                {"id": "c"},
                {"id": "h", "type": "shallow",
                 "default": {"target": "nope"}}]}]}, "INVALID_HISTORY")
        self.assert_error({"states": [
            {"id": "p", "states": [
                {"id": "c"},
                {"id": "h", "type": "shallow",
                 "default": {"target": "z"}}]},
            {"id": "z"}]}, "INVALID_HISTORY")

    def test_invalid_transition(self):
        self.assert_error({"states": [
            {"id": "a", "transitions": [
                {"event": "e", "target": "a", "type": "sideways"}]}]},
            "INVALID_TRANSITION")
        self.assert_error({"states": [
            {"id": "a", "transitions": [{"event": 3}]}]},
            "INVALID_TRANSITION")
        self.assert_error({"states": [
            {"id": "a", "transitions": [{"event": "e", "in": "nope"}]}]},
            "INVALID_TRANSITION")

    def test_microstep_loop(self):
        self.assert_error({"states": [
            {"id": "a", "transitions": [{"target": "b"}]},
            {"id": "b", "transitions": [{"target": "a"}]}]},
            "MICROSTEP_LOOP")
