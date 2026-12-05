import json
import unittest
from pathlib import Path

from kafkagroup import assign_range, evaluate_case
from kafkagroup.group import assign_roundrobin, compute, op_lso, op_group, Group

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def member(subscription, owned=(), generation=-1):
    return {"subscription": list(subscription), "owned": [tuple(tp) for tp in owned], "generation": generation}


class BasicGroupTest(unittest.TestCase):
    def test_basic_fixture(self):
        rng, rr, sticky, group, lso = load("basic_kafkagroup.json")["results"]
        self.assertEqual(rng["assignment"]["c2"], [["orders", 3], ["orders", 4]])
        self.assertEqual(rr["assignment"]["c1"], [["orders", 0], ["orders", 2], ["orders", 4]])
        self.assertFalse(sticky["followup_required"])
        self.assertEqual(group["generation"], 2)
        self.assertEqual(group["committed"], [["orders", 0, 42]])
        self.assertEqual(lso["read_committed"], [0, 1, 2, 4])

    def test_range_single_topic(self):
        members = {"a": {"subscription": ["t"]}, "b": {"subscription": ["t"]}}
        out = assign_range({"t": 3}, members)
        self.assertEqual(out["a"], [("t", 0), ("t", 1)])
        self.assertEqual(out["b"], [("t", 2)])


class RoundRobinTest(unittest.TestCase):
    def test_global_round_robin_across_topics(self):
        # Kafka RoundRobinAssignor keeps one cursor across topics; with equal
        # subscription it simply alternates every partition of the sorted list.
        members = {"a": member(["t1", "t2"]), "b": member(["t1", "t2"])}
        out = assign_roundrobin({"t1": 2, "t2": 2}, members)
        self.assertEqual(out["a"], [("t1", 0), ("t2", 0)])
        self.assertEqual(out["b"], [("t1", 1), ("t2", 1)])

    def test_round_robin_skips_unsubscribed_topic(self):
        members = {"a": member(["t1"]), "b": member(["t1", "t2"])}
        out = assign_roundrobin({"t1": 2, "t2": 2}, members)
        self.assertEqual(sum(len(v) for v in out.values()), 4)
        self.assertFalse(any(tp[0] == "t2" for tp in out["a"]))


class CooperativeTwoPhaseTest(unittest.TestCase):
    def test_first_round_revokes_and_pends_without_double_ownership(self):
        members = {
            "a": member(["orders"], [("orders", 0), ("orders", 1), ("orders", 2), ("orders", 3)]),
            "b": member(["orders"], []),
        }
        res = compute("cooperative-sticky", {"orders": 4}, members)
        self.assertTrue(res["followup_required"])
        # New owner must not receive migrated partitions this round (no overlap).
        self.assertEqual(res["assignment"]["b"], [])
        self.assertEqual(res["pending"]["b"], [("orders", 2), ("orders", 3)])
        self.assertEqual(res["revoked"]["a"], [("orders", 2), ("orders", 3)])
        # Every partition is owned at most once in this round's assignment.
        owned = [tp for tps in res["assignment"].values() for tp in tps]
        self.assertEqual(len(owned), len(set(owned)))

    def test_second_round_after_acknowledgement_hands_over(self):
        # After the revoking member reports only the kept partitions, the
        # pending partitions are delivered and no follow-up is needed.
        members = {
            "a": member(["orders"], [("orders", 0), ("orders", 1)]),
            "b": member(["orders"], []),
        }
        res = compute("cooperative-sticky", {"orders": 4}, members)
        self.assertFalse(res["followup_required"])
        self.assertEqual(res["assignment"]["b"], [("orders", 2), ("orders", 3)])
        self.assertEqual(res["pending"]["b"], [])

    def test_claim_conflict_prefers_higher_generation_then_smaller_id(self):
        members = {
            "a": member(["orders"], [("orders", 0)], generation=1),
            "b": member(["orders"], [("orders", 0)], generation=2),
            "c": member(["orders"], [("orders", 1)], generation=2),
            "d": member(["orders"], [("orders", 1)], generation=2),
        }
        res = compute("cooperative-sticky", {"orders": 2}, members)
        self.assertEqual(res["assignment"]["b"], [("orders", 0)])
        self.assertEqual(res["assignment"]["c"], [("orders", 1)])
        self.assertNotIn(("orders", 0), res["assignment"]["a"])
        self.assertNotIn(("orders", 1), res["assignment"]["d"])

    def test_group_runs_two_generations_for_incremental_move(self):
        g = Group("cooperative-sticky", {"orders": 4}, 10000)
        g.handle({"type": "join", "now": 0, "member": "a", "subscription": ["orders"]})
        g.handle({"type": "join", "now": 100, "member": "b", "subscription": ["orders"]})
        self.assertEqual(g.generation, 3)  # 1 for the first join, then two phases

class GroupValidationTest(unittest.TestCase):
    def _run(self, events, strategy="range", topics=None, timeout=None):
        op = {"strategy": strategy, "topics": topics or {"orders": 4}, "events": events}
        if timeout is not None:
            op["session_timeout_ms"] = timeout
        return op_group(op)

    def test_unknown_member_precedes_illegal_generation(self):
        out = self._run([
            {"type": "join", "now": 0, "member": "a", "subscription": ["orders"]},
            {"type": "heartbeat", "now": 10, "member": "ghost", "generation": 99},
        ])
        self.assertEqual(out["events"][1]["error_code"], "UNKNOWN_MEMBER_ID")

    def test_illegal_generation_for_known_member(self):
        out = self._run([
            {"type": "join", "now": 0, "member": "a", "subscription": ["orders"]},
            {"type": "heartbeat", "now": 10, "member": "a", "generation": 7},
        ])
        self.assertEqual(out["events"][1]["error_code"], "ILLEGAL_GENERATION")

    def test_partition_not_assigned(self):
        out = self._run([
            {"type": "join", "now": 0, "member": "a", "subscription": ["orders"]},
            {"type": "join", "now": 5, "member": "b", "subscription": ["orders"]},
            {"type": "commit", "now": 10, "member": "a", "generation": 2,
             "offsets": [["orders", 3, 5]]},
        ])
        self.assertEqual(out["events"][2]["error_code"], "PARTITION_NOT_ASSIGNED")

    def test_session_timeout_boundary_is_inclusive(self):
        # session_timeout_ms == 1000; expiry happens when elapsed == timeout.
        out = self._run([
            {"type": "join", "now": 0, "member": "a", "subscription": ["orders"]},
            {"type": "heartbeat", "now": 1000, "member": "a", "generation": 1},
        ], timeout=1000)
        # a expired exactly at 1000, its heartbeat is rejected as unknown.
        self.assertEqual(out["events"][1]["expired"], ["a"])
        self.assertEqual(out["events"][1]["error_code"], "UNKNOWN_MEMBER_ID")

    def test_successful_commit_refreshes_heartbeat(self):
        g = Group("range", {"orders": 4}, 1000)
        g.handle({"type": "join", "now": 0, "member": "a", "subscription": ["orders"]})
        g.handle({"type": "commit", "now": 900, "member": "a", "generation": 1,
                  "offsets": [["orders", 0, 1]]})
        g.handle({"type": "heartbeat", "now": 1700, "member": "a", "generation": 1})
        # 900 + 1000 = 1900 > 1700, so the commit kept the session alive.
        self.assertEqual(g.members, {"a": {"subscription": ["orders"], "heartbeat": 1700}})


class LsoTest(unittest.TestCase):
    def test_control_record_at_or_beyond_hw_is_unstable(self):
        recs = [
            {"offset": 0, "transactional": True, "pid": 1},
            {"offset": 1, "kind": "commit", "pid": 1},
        ]
        # HW==1 puts the commit control record at the watermark, i.e. not yet
        # complete -> LSO falls back to the first offset of the open txn.
        out = op_lso({"high_watermark": 1, "records": recs})
        self.assertEqual(out["lso"], 0)
        self.assertEqual(out["read_committed"], [])

    def test_lso_min_of_open_txn_and_hw(self):
        out = op_lso({"high_watermark": 3, "records": [
            {"offset": 0},
            {"offset": 1, "transactional": True, "pid": 2},
            {"offset": 2},
        ]})
        self.assertEqual(out["lso"], 1)
        self.assertEqual(out["read_committed"], [0])

    def test_aborted_transaction_excluded_and_reported(self):
        out = op_lso({"high_watermark": 3, "records": [
            {"offset": 0, "transactional": True, "pid": 9},
            {"offset": 1, "kind": "abort", "pid": 9},
            {"offset": 2},
        ]})
        self.assertEqual(out["read_committed"], [2])
        self.assertEqual(out["aborted_transactions"], [{"pid": 9, "first_offset": 0}])


if __name__ == "__main__":
    unittest.main()
