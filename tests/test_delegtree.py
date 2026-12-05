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


def run(tasks, events, **kw):
    doc = {"name": "t", "tasks": tasks, "events": events}
    doc.update(kw)
    return evaluate_case(doc)


def states(rep):
    return {t["id"]: t["state"] for t in rep["tasks"]}


class CancelCascadeTest(unittest.TestCase):
    TASKS = [
        {"id": "root", "join": {"mode": "ALL"}},
        {"id": "mid", "parent": "root"},
        {"id": "leaf", "parent": "mid"},
        {"id": "side", "parent": "root"},
    ]

    def test_cancel_cascades_to_all_descendants(self):
        rep = run(self.TASKS, [
            {"type": "start", "task": "root"},
            {"type": "start", "task": "mid"},
            {"type": "start", "task": "leaf"},
            {"type": "cancel", "task": "root"},
        ])
        self.assertEqual(rep["steps"][3]["changed"], [
            {"task": "leaf", "state": "CANCELLED"},
            {"task": "mid", "state": "CANCELLED"},
            {"task": "root", "state": "CANCELLED"},
            {"task": "side", "state": "CANCELLED"},
        ])
        self.assertTrue(all(t["state"] == "CANCELLED" for t in rep["tasks"]))

    def test_cancel_pending_task_allowed(self):
        rep = run([{"id": "a"}], [{"type": "cancel", "task": "a"}])
        self.assertEqual(rep["steps"][0]["code"], None)
        self.assertEqual(states(rep), {"a": "CANCELLED"})

    def test_join_success_cancels_siblings(self):
        rep = run([
            {"id": "root", "join": {"mode": "ANY"}},
            {"id": "fast", "parent": "root"},
            {"id": "slow", "parent": "root"},
        ], [
            {"type": "start", "task": "root"},
            {"type": "start", "task": "fast"},
            {"type": "succeed", "task": "fast"},
        ])
        self.assertEqual(rep["steps"][2]["changed"], [
            {"task": "fast", "state": "SUCCEEDED"},
            {"task": "root", "state": "SUCCEEDED"},
            {"task": "slow", "state": "CANCELLED"},
        ])

    def test_failed_join_cancels_running_descendants(self):
        rep = run([
            {"id": "root", "join": {"mode": "ALL"}},
            {"id": "bad", "parent": "root", "max_retries": 0},
            {"id": "hub", "parent": "root"},
            {"id": "leaf", "parent": "hub"},
        ], [
            {"type": "start", "task": "root"},
            {"type": "start", "task": "bad"},
            {"type": "start", "task": "hub"},
            {"type": "start", "task": "leaf"},
            {"type": "fail", "task": "bad"},
        ])
        self.assertEqual(states(rep), {"root": "FAILED", "bad": "FAILED",
                                       "hub": "CANCELLED", "leaf": "CANCELLED"})


class JoinBarrierTest(unittest.TestCase):
    def test_quorum_succeeds_at_k_and_ignores_rest(self):
        rep = run([
            {"id": "q", "join": {"mode": "QUORUM", "k": 2}},
            {"id": "a", "parent": "q"},
            {"id": "b", "parent": "q"},
            {"id": "c", "parent": "q"},
        ], [
            {"type": "start", "task": "q"},
            {"type": "start", "task": "a"},
            {"type": "start", "task": "b"},
            {"type": "start", "task": "c"},
            {"type": "succeed", "task": "a"},
            {"type": "succeed", "task": "b"},
        ])
        self.assertEqual(states(rep), {"q": "SUCCEEDED", "a": "SUCCEEDED",
                                       "b": "SUCCEEDED", "c": "CANCELLED"})

    def test_quorum_fails_when_remaining_insufficient(self):
        rep = run([
            {"id": "q", "join": {"mode": "QUORUM", "k": 2}},
            {"id": "a", "parent": "q", "max_retries": 0},
            {"id": "b", "parent": "q", "max_retries": 0},
            {"id": "c", "parent": "q"},
        ], [
            {"type": "start", "task": "q"},
            {"type": "start", "task": "a"},
            {"type": "start", "task": "b"},
            {"type": "start", "task": "c"},
            {"type": "fail", "task": "a"},
            {"type": "fail", "task": "b"},
        ])
        # first failure: q stays RUNNING because b and c can still reach k=2
        self.assertEqual(rep["steps"][4]["changed"], [{"task": "a", "state": "FAILED"}])
        self.assertEqual(rep["steps"][5]["changed"], [
            {"task": "b", "state": "FAILED"},
            {"task": "c", "state": "CANCELLED"},
            {"task": "q", "state": "FAILED"},
        ])

    def test_any_fails_when_all_children_failed(self):
        rep = run([
            {"id": "q", "join": {"mode": "ANY"}},
            {"id": "a", "parent": "q", "max_retries": 0},
        ], [
            {"type": "start", "task": "q"},
            {"type": "start", "task": "a"},
            {"type": "fail", "task": "a"},
        ])
        self.assertEqual(states(rep), {"q": "FAILED", "a": "FAILED"})

    def test_nested_joins_settle_bottom_up(self):
        rep = run([
            {"id": "top", "join": {"mode": "ALL"}},
            {"id": "inner", "parent": "top", "join": {"mode": "ALL"}},
            {"id": "x", "parent": "inner"},
            {"id": "y", "parent": "top"},
        ], [
            {"type": "start", "task": "top"},
            {"type": "start", "task": "inner"},
            {"type": "start", "task": "x"},
            {"type": "start", "task": "y"},
            {"type": "succeed", "task": "x"},
            {"type": "succeed", "task": "y"},
        ])
        # inner settles as soon as its only child succeeds
        self.assertEqual(rep["steps"][4]["changed"], [
            {"task": "inner", "state": "SUCCEEDED"},
            {"task": "x", "state": "SUCCEEDED"},
        ])
        # top settles bottom-up once y finishes too
        self.assertEqual(rep["steps"][5]["changed"], [
            {"task": "top", "state": "SUCCEEDED"},
            {"task": "y", "state": "SUCCEEDED"},
        ])

    def test_join_tasks_reject_succeed_and_fail(self):
        rep = run([
            {"id": "q", "join": {"mode": "ALL"}},
            {"id": "a", "parent": "q"},
        ], [
            {"type": "succeed", "task": "q"},
            {"type": "start", "task": "q"},
            {"type": "succeed", "task": "q"},
            {"type": "fail", "task": "q"},
        ])
        self.assertEqual([s["code"] for s in rep["steps"]],
                         ["JOIN_MANAGED", None, "JOIN_MANAGED", "JOIN_MANAGED"])


class RetryTest(unittest.TestCase):
    def test_fail_retries_then_succeeds(self):
        rep = run([{"id": "a"}], [
            {"type": "start", "task": "a"},
            {"type": "fail", "task": "a"},
            {"type": "succeed", "task": "a"},
        ])  # default max_retries is 1
        step = rep["steps"][1]
        self.assertEqual((step["ok"], step["code"], step["changed"]), (True, "RETRIED", []))
        self.assertEqual(rep["tasks"][0], {"id": "a", "state": "SUCCEEDED", "retries": 1})

    def test_retries_exhausted_fails(self):
        rep = run([{"id": "a"}], [
            {"type": "start", "task": "a"},
            {"type": "fail", "task": "a"},
            {"type": "fail", "task": "a"},
        ])
        self.assertEqual([s["code"] for s in rep["steps"]], [None, "RETRIED", None])
        self.assertEqual(rep["tasks"][0], {"id": "a", "state": "FAILED", "retries": 1})

    def test_task_level_override_and_zero(self):
        rep = run([
            {"id": "a", "max_retries": 0},
            {"id": "b", "max_retries": 2},
        ], [
            {"type": "start", "task": "a"},
            {"type": "start", "task": "b"},
            {"type": "fail", "task": "a"},
            {"type": "fail", "task": "b"},
            {"type": "fail", "task": "b"},
            {"type": "fail", "task": "b"},
        ], max_retries=5)
        self.assertEqual([s["code"] for s in rep["steps"]],
                         [None, None, None, "RETRIED", "RETRIED", None])
        self.assertEqual(rep["tasks"][0], {"id": "a", "state": "FAILED", "retries": 0})
        self.assertEqual(rep["tasks"][1], {"id": "b", "state": "FAILED", "retries": 2})


class DeadlockTest(unittest.TestCase):
    TASKS = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    STARTS = [{"type": "start", "task": t} for t in "abc"]

    def test_self_wait_is_deadlock(self):
        rep = run(self.TASKS, self.STARTS + [{"type": "wait", "task": "a", "on": "a"}])
        self.assertEqual(rep["steps"][3]["code"], "DEADLOCK_DETECTED")
        self.assertEqual(rep["deadlocks"], 1)

    def test_cycle_edge_rejected_and_not_recorded(self):
        rep = run(self.TASKS, self.STARTS + [
            {"type": "wait", "task": "a", "on": "b"},
            {"type": "wait", "task": "b", "on": "a"},  # cycle, rejected
            {"type": "wait", "task": "c", "on": "b"},
            {"type": "wait", "task": "a", "on": "c"},  # fine: b->a was dropped
        ])
        codes = [s["code"] for s in rep["steps"]]
        self.assertEqual(codes[3:], [None, "DEADLOCK_DETECTED", None, None])
        self.assertEqual(rep["deadlocks"], 1)

    def test_transitive_cycle_detected(self):
        rep = run(self.TASKS, self.STARTS + [
            {"type": "wait", "task": "a", "on": "b"},
            {"type": "wait", "task": "b", "on": "c"},
            {"type": "wait", "task": "c", "on": "a"},
        ])
        self.assertEqual(rep["steps"][5]["code"], "DEADLOCK_DETECTED")

    def test_join_task_implicitly_waits_on_children(self):
        rep = run([
            {"id": "q", "join": {"mode": "ALL"}},
            {"id": "a", "parent": "q"},
        ], [
            {"type": "start", "task": "q"},
            {"type": "start", "task": "a"},
            {"type": "wait", "task": "a", "on": "q"},
        ])
        self.assertEqual(rep["steps"][2]["code"], "DEADLOCK_DETECTED")

    def test_terminal_tasks_leave_the_graph(self):
        rep = run(self.TASKS, self.STARTS + [
            {"type": "wait", "task": "a", "on": "b"},
            {"type": "succeed", "task": "b"},
            {"type": "wait", "task": "c", "on": "a"},
            {"type": "wait", "task": "a", "on": "b"},  # no-op: b is terminal, not in graph
            {"type": "wait", "task": "c", "on": "b"},  # no-op for the same reason
        ])
        self.assertEqual([s["code"] for s in rep["steps"][3:]], [None, None, None, None, None])
        self.assertEqual(rep["deadlocks"], 0)

    def test_wait_requires_running(self):
        rep = run(self.TASKS, [{"type": "wait", "task": "a", "on": "b"}])
        self.assertEqual(rep["steps"][0]["code"], "INVALID_TRANSITION")


class TerminalGuardTest(unittest.TestCase):
    def test_same_kind_event_is_duplicate(self):
        rep = run([{"id": "a"}, {"id": "b"}, {"id": "c"}], [
            {"type": "start", "task": "a"},
            {"type": "start", "task": "b"},
            {"type": "start", "task": "c"},
            {"type": "succeed", "task": "a"},
            {"type": "cancel", "task": "b"},
            {"type": "fail", "task": "c"},
            {"type": "succeed", "task": "a"},
            {"type": "cancel", "task": "b"},
            {"type": "fail", "task": "c"},
        ], max_retries=0)
        tail = rep["steps"][6:]
        self.assertEqual([s["code"] for s in tail], ["DUPLICATE"] * 3)
        self.assertTrue(all(s["ok"] and s["changed"] == [] for s in tail))

    def test_other_events_are_already_terminal(self):
        rep = run([{"id": "a"}], [
            {"type": "start", "task": "a"},
            {"type": "succeed", "task": "a"},
            {"type": "cancel", "task": "a"},
            {"type": "fail", "task": "a"},
            {"type": "start", "task": "a"},
            {"type": "wait", "task": "a", "on": "a"},
        ])
        codes = [s["code"] for s in rep["steps"][2:]]
        self.assertEqual(codes, ["ALREADY_TERMINAL"] * 4)
        self.assertEqual(rep["deadlocks"], 0)  # terminal guard wins over deadlock check

    def test_terminal_guard_beats_join_managed(self):
        rep = run([
            {"id": "q", "join": {"mode": "ANY"}},
            {"id": "a", "parent": "q"},
        ], [
            {"type": "start", "task": "q"},
            {"type": "start", "task": "a"},
            {"type": "succeed", "task": "a"},   # q settles to SUCCEEDED
            {"type": "succeed", "task": "q"},   # same kind -> DUPLICATE, not JOIN_MANAGED
            {"type": "fail", "task": "q"},
        ])
        self.assertEqual([s["code"] for s in rep["steps"][3:]], ["DUPLICATE", "ALREADY_TERMINAL"])


class ValidationTest(unittest.TestCase):
    def assert_bad(self, doc):
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def base(self, **kw):
        doc = {"name": "t", "tasks": [{"id": "a"}], "events": [{"type": "start", "task": "a"}]}
        doc.update(kw)
        return doc

    def test_parent_cycle_rejected(self):
        self.assert_bad(self.base(tasks=[{"id": "a", "parent": "b"}, {"id": "b", "parent": "a"}]))

    def test_join_requires_children(self):
        self.assert_bad(self.base(tasks=[{"id": "a", "join": {"mode": "ALL"}}]))

    def test_quorum_k_bounds(self):
        for k in (0, 2, -1, "1", True):
            self.assert_bad(self.base(tasks=[{"id": "q", "join": {"mode": "QUORUM", "k": k}},
                                             {"id": "a", "parent": "q"}]))
        self.assert_bad(self.base(tasks=[{"id": "q", "join": {"mode": "QUORUM"}},
                                         {"id": "a", "parent": "q"}]))

    def test_k_only_on_quorum(self):
        self.assert_bad(self.base(tasks=[{"id": "q", "join": {"mode": "ALL", "k": 1}},
                                         {"id": "a", "parent": "q"}]))

    def test_max_retries_bounds(self):
        for bad in (-1, 6, "1", True):
            self.assert_bad(self.base(max_retries=bad))
            self.assert_bad(self.base(tasks=[{"id": "a", "max_retries": bad}]))
        rep = run([{"id": "a"}], [{"type": "start", "task": "a"}], max_retries=5)
        self.assertTrue(rep["valid"])

    def test_event_shape(self):
        self.assert_bad(self.base(events=[{"type": "wait", "task": "a"}]))
        self.assert_bad(self.base(events=[{"type": "wait", "task": "a", "on": "zz"}]))
        self.assert_bad(self.base(events=[{"type": "start", "task": "a", "on": "a"}]))
        self.assert_bad(self.base(events=[{"type": "start", "task": "zz"}]))
        self.assert_bad(self.base(events=[{"type": "poke", "task": "a"}]))

    def test_bad_ids(self):
        self.assert_bad(self.base(tasks=[{"id": ""}]))
        self.assert_bad(self.base(tasks=[{"id": "a"}, {"id": "a"}]))
        self.assert_bad(self.base(tasks=[]))
        self.assert_bad({"tasks": [{"id": "a"}], "events": [{"type": "start", "task": "a"}]})


class StrictFixtureTest(unittest.TestCase):
    def test_full_trace(self):
        rep = load("strict_delegtree.json")
        codes = [s["code"] for s in rep["steps"]]
        self.assertEqual(codes[6], "RETRIED")            # r2 first fail, 1 retry left
        self.assertEqual(codes[8], "ALREADY_TERMINAL")   # r3 cancelled by research settling
        self.assertEqual(codes[9], "DUPLICATE")          # cancel on CANCELLED r3
        self.assertEqual(codes[14], "DEADLOCK_DETECTED")  # c2 -> c1 closes a cycle
        self.assertEqual(codes[15], "DEADLOCK_DETECTED")  # c2 -> code waits on its join parent
        self.assertEqual(codes[17], "JOIN_MANAGED")       # code is an ANY join task
        self.assertEqual(codes[21:], ["ALREADY_TERMINAL", "ALREADY_TERMINAL"])
        self.assertEqual(rep["deadlocks"], 2)
        self.assertEqual(states(rep), {
            "root": "FAILED", "research": "SUCCEEDED", "r1": "SUCCEEDED",
            "r2": "SUCCEEDED", "r3": "CANCELLED", "code": "CANCELLED",
            "c1": "CANCELLED", "c2": "FAILED", "review": "CANCELLED",
            "lint": "CANCELLED",
        })
        self.assertEqual(rep["tasks"][5], {"id": "r2", "state": "SUCCEEDED", "retries": 1})
        # review cancelled -> lint cascades -> root's ALL barrier fails -> code/c1 cascade
        self.assertEqual(rep["steps"][20]["changed"], [
            {"task": "c1", "state": "CANCELLED"},
            {"task": "code", "state": "CANCELLED"},
            {"task": "lint", "state": "CANCELLED"},
            {"task": "review", "state": "CANCELLED"},
            {"task": "root", "state": "FAILED"},
        ])


if __name__ == "__main__":
    unittest.main()
