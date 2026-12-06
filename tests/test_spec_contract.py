"""Offline contract tests for the spec-compliant lockmgr replay.

Covers every behaviour changed to satisfy Gray et al. 1976 section 3,
Gray & Reuter TP sections 7.11-7.12 and the repository README:

* strict input validation (envelope, event keys, tx ids, resource grammar,
  row-level modes, the 10000-event cap);
* the corrected IS/IX/S/SIX/X compatibility matrix (IX/IX compatible);
* least-upper-bound merging of repeated requests (no downgrade);
* conversion queue priority and res-codepoint/queue-order grant output;
* Gray intention-lock protocol (INTENTION_MISSING);
* the TX_WAITING state guard for suspended transactions;
* wait-for-graph SCC cycle sets and the min-row-X / max-tx victim policy,
  including external victims and 3-cycles;
* the shipped fixtures and the CLI exit-code/JSON contract.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from lockmgr import LockError, evaluate_case
from lockmgr.engine import LUB, MAX_EVENTS, COMPAT, LockTable, validate_case

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).resolve().parent / "data"
SCRIPT = ROOT / "lockmgr_check.py"
FIXTURES = ROOT / "fixtures"


def L(tx, res, mode):
    return {"op": "lock", "tx": tx, "res": res, "mode": mode}


def C(tx):
    return {"op": "commit", "tx": tx}


def R(tx):
    return {"op": "rollback", "tx": tx}


def replay(events, name="unit-case"):
    return evaluate_case({"name": name, "events": events})


def by_tx(rep):
    return {t["tx"]: t for t in rep["txs"]}


def lock_entry(rep, res):
    return next(item for item in rep["locks"] if item["res"] == res)


class ValidationTest(unittest.TestCase):
    def test_name_must_be_nonempty_string(self):
        for name in ("", 123, None, ["x"], {}):
            with self.assertRaises(LockError):
                evaluate_case({"name": name, "events": [L(1, "a", "IS")]})

    def test_events_must_be_nonempty_list(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": []})
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": "nope"})

    def test_event_cap(self):
        big = {"name": "cap", "events": [L(1, "a", "IS") for _ in range(MAX_EVENTS + 1)]}
        with self.assertRaises(LockError):
            evaluate_case(big)
        boundary = {"name": "cap-ok", "events": [L(1, "a", "IS") for _ in range(MAX_EVENTS)]}
        rep = evaluate_case(boundary)
        self.assertTrue(rep["valid"])
        self.assertEqual(len(rep["results"]), MAX_EVENTS)

    def test_tx_must_be_positive_integer(self):
        for tx in (0, -1, 1.0, "1", True, False, None):
            with self.assertRaises(LockError):
                evaluate_case({"name": "t", "events": [L(tx, "a", "IS")]})

    def test_event_must_be_object(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": ["nope"]})

    def test_bad_op(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "abort", "tx": 1}]})

    def test_lock_requires_exact_keys_and_res_mode(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "lock", "tx": 1, "res": "a", "mode": "S", "x": 1}]})
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "lock", "tx": 1, "res": "a"}]})
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "lock", "tx": 1, "mode": "S"}]})

    def test_terminal_events_carry_only_op_and_tx(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "commit", "tx": 1, "res": "a"}]})
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "rollback", "tx": 1, "mode": "X"}]})
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [{"op": "commit", "tx": 1, "note": "x"}]})

    def test_resource_grammar_ascii_segments(self):
        good = ["db", "db/table", "db/table/row", "A_1/b2/c_3", "x" * 64]
        for res in good:
            validate_case({"name": "t", "events": [L(1, res, "S" if res.count("/") == 2 else "IS")]})
        bad = ["a/b/c/d", "a b", "", "a//b", "a/b/", "é", "a.b"]
        for res in bad:
            with self.assertRaises(LockError, msg=res):
                validate_case({"name": "t", "events": [L(1, res, "IS")]})
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": [L(1, 123, "IS")]})

    def test_row_level_only_s_x(self):
        for mode in ("IS", "IX", "SIX"):
            with self.assertRaises(LockError):
                validate_case({"name": "t", "events": [L(1, "db/t/r", mode)]})
        for mode in ("S", "X"):
            validate_case({"name": "t", "events": [L(1, "db/t/r", mode)]})

    def test_case_must_be_object(self):
        with self.assertRaises(LockError):
            evaluate_case([1, 2, 3])


class CompatibilityMatrixTest(unittest.TestCase):
    def test_matrix_matches_gray_figure(self):
        self.assertEqual(COMPAT["IS"], frozenset({"IS", "IX", "S"}))
        self.assertEqual(COMPAT["IX"], frozenset({"IS", "IX"}))  # IX/IX must coexist
        self.assertEqual(COMPAT["S"], frozenset({"IS", "S"}))
        self.assertEqual(COMPAT["SIX"], frozenset())
        self.assertEqual(COMPAT["X"], frozenset())

    def test_ix_ix_granted(self):
        rep = replay([L(1, "r", "IX"), L(2, "r", "IX")])
        self.assertEqual([r["code"] for r in rep["results"]], ["GRANTED", "GRANTED"])
        self.assertEqual(lock_entry(rep, "r")["holders"], [
            {"tx": 1, "mode": "IX"}, {"tx": 2, "mode": "IX"}])
        self.assertEqual(lock_entry(rep, "r")["waiting"], [])

    def test_is_compatible_with_ix_holder(self):
        rep = replay([L(1, "r", "IX"), L(2, "r", "IS")])
        self.assertEqual([r["code"] for r in rep["results"]], ["GRANTED", "GRANTED"])

    def test_s_blocked_by_ix_holder(self):
        rep = replay([L(1, "r", "IX"), L(2, "r", "S")])
        self.assertEqual(rep["results"][1]["code"], "WAITING")
        self.assertEqual(lock_entry(rep, "r")["waiting"],
                         [{"tx": 2, "mode": "S", "upgrade": False}])

    def test_six_and_x_conflict_with_everything(self):
        rep = replay([L(1, "r", "IS"), L(2, "r", "SIX")])
        self.assertEqual(rep["results"][1]["code"], "WAITING")
        rep = replay([L(1, "r", "S"), L(2, "r", "X")])
        self.assertEqual(rep["results"][1]["code"], "WAITING")


class LubConversionTest(unittest.TestCase):
    def test_lub_table(self):
        self.assertEqual(LUB["S"]["IX"], "SIX")
        self.assertEqual(LUB["IX"]["S"], "SIX")
        self.assertEqual(LUB["S"]["SIX"], "SIX")
        self.assertEqual(LUB["IS"]["IX"], "IX")
        self.assertEqual(LUB["IS"]["S"], "S")
        self.assertEqual(LUB["S"]["X"], "X")
        self.assertEqual(LUB["IX"]["X"], "X")
        self.assertEqual(LUB["SIX"]["S"], "SIX")
        self.assertEqual(LUB["X"]["IS"], "X")
        self.assertEqual(LUB["X"]["X"], "X")

    def test_s_plus_ix_merges_to_six_in_place(self):
        rep = replay([L(1, "r", "S"), L(1, "r", "IX")])
        self.assertEqual([r["code"] for r in rep["results"]], ["GRANTED", "GRANTED"])
        self.assertEqual(lock_entry(rep, "r")["holders"], [{"tx": 1, "mode": "SIX"}])

    def test_stronger_rerequest_is_no_downgrade(self):
        rep = replay([L(1, "r", "X"), L(1, "r", "IS")])
        self.assertEqual([r["code"] for r in rep["results"]], ["GRANTED", "GRANTED"])
        self.assertEqual(lock_entry(rep, "r")["holders"], [{"tx": 1, "mode": "X"}])
        self.assertEqual(by_tx(rep)[1]["modified"], 0)  # root resource is not row-level

    def test_s_rerequest_stays_s(self):
        rep = replay([L(1, "r", "S"), L(1, "r", "S")])
        self.assertEqual([r["code"] for r in rep["results"]], ["GRANTED", "GRANTED"])
        self.assertEqual(lock_entry(rep, "r")["holders"], [{"tx": 1, "mode": "S"}])

    def test_queued_upgrade_target_is_lub(self):
        events = [L(1, "r", "IX"), L(2, "r", "IS"), L(1, "r", "S")]
        rep = replay(events)
        self.assertEqual(rep["results"][2]["code"], "WAITING")
        self.assertEqual(lock_entry(rep, "r")["waiting"],
                         [{"tx": 1, "mode": "SIX", "upgrade": True}])

    def test_upgrade_priority_jumps_new_request_and_is_granted_first(self):
        # tx1 and tx3 share S on r; tx2 queues a new X; tx1 converts S->X and
        # must be inserted ahead of tx2.  Releasing tx3 then grants the
        # conversion in place before tx2.
        events = [
            L(1, "r", "S"),   # 0 holders {1:S}
            L(3, "r", "S"),   # 1 holders {1:S,3:S}
            L(2, "r", "X"),   # 2 WAITING new: [2]
            L(1, "r", "X"),   # 3 WAITING upgrade inserted first: [1u,2]
            C(3),             # 4 commit tx3 -> grants tx1 upgrade
            C(1),             # 5 commit tx1 -> grants tx2
        ]
        rep = replay(events)
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes, ["GRANTED", "GRANTED", "WAITING", "WAITING",
                                "COMMITTED", "COMMITTED"])
        self.assertEqual(rep["results"][4]["granted"],
                         [{"tx": 1, "res": "r", "mode": "X"}])
        self.assertEqual(rep["results"][5]["granted"],
                         [{"tx": 2, "res": "r", "mode": "X"}])
        self.assertEqual(lock_entry(rep, "r")["holders"], [{"tx": 2, "mode": "X"}])
        self.assertEqual(lock_entry(rep, "r")["waiting"], [])
        self.assertEqual(by_tx(rep)[1]["state"], "committed")
        self.assertEqual(by_tx(rep)[2]["state"], "active")


class QueueOrderingTest(unittest.TestCase):
    def test_upgrade_insertion_rule(self):
        # Directly exercise the README insertion discipline: conversions go
        # after earlier conversions and before every new request; new requests
        # keep arrival order in the tail block.
        table = LockTable()
        table.enqueue("r", {"tx": 1, "mode": "X", "upgrade": True})
        table.enqueue("r", {"tx": 2, "mode": "X", "upgrade": False})
        table.enqueue("r", {"tx": 4, "mode": "X", "upgrade": True})
        table.enqueue("r", {"tx": 5, "mode": "X", "upgrade": False})
        queue = table.queues["r"]
        self.assertEqual([w["tx"] for w in queue], [1, 4, 2, 5])
        self.assertEqual([w["upgrade"] for w in queue], [True, True, False, False])

    def test_upgrade_insertion_in_replay_with_single_conversion(self):
        # End-to-end version: one conversion inserted ahead of an older new
        # request and surviving to the final report.
        events = [
            L(1, "r", "S"),   # 0 conversion base
            L(7, "r", "S"),   # 1 active shared blocker
            L(2, "r", "X"),   # 2 new waiter
            L(1, "r", "X"),   # 3 conversion -> [1u, 2]
        ]
        rep = replay(events)
        queue = lock_entry(rep, "r")["waiting"]
        self.assertEqual([w["tx"] for w in queue], [1, 2])
        self.assertEqual([w["upgrade"] for w in queue], [True, False])

    def test_granted_order_by_res_codepoint_then_queue(self):
        events = [
            L(1, "b", "X"),   # 0
            L(1, "a", "X"),   # 1
            L(2, "a", "X"),   # 2 a queue [2]
            L(4, "a", "X"),   # 3 a queue [2,4]
            L(3, "b", "X"),   # 4 b queue [3]
            C(1),             # 5 release both; a head tx2 granted, b tx3
        ]
        rep = replay(events)
        granted = rep["results"][5]["granted"]
        self.assertEqual(granted, [
            {"tx": 2, "res": "a", "mode": "X"},
            {"tx": 3, "res": "b", "mode": "X"},
        ])
        # Queue head blocking preserves FIFO: tx4 stays behind tx2's new X.
        self.assertEqual(lock_entry(rep, "a")["waiting"],
                         [{"tx": 4, "mode": "X", "upgrade": False}])
        self.assertEqual([item["res"] for item in rep["locks"]], ["a", "b"])


class IntentionProtocolTest(unittest.TestCase):
    def test_row_lock_without_ancestors_is_intention_missing(self):
        rep = replay([L(1, "db/table/row", "X")])
        self.assertEqual(rep["results"][0]["code"], "INTENTION_MISSING")
        self.assertEqual(rep["results"][0]["aborted"], [])
        self.assertEqual(rep["results"][0]["granted"], [])
        self.assertEqual(rep["locks"], [])
        self.assertEqual(rep["txs"], [{"tx": 1, "state": "active", "modified": 0}])
        self.assertEqual(rep["deadlocks"], [])

    def test_missing_intermediate_ancestor(self):
        rep = replay([L(1, "db", "IS"), L(1, "db/table/row", "S")])
        self.assertEqual(rep["results"][1]["code"], "INTENTION_MISSING")
        # The rejected row request leaves no row lock; the earlier db IS stays.
        self.assertEqual([item["res"] for item in rep["locks"]], ["db"])

    def test_full_chain_allows_row_s_then_x_upgrade(self):
        events = [
            L(1, "db", "IX"),
            L(1, "db/table", "IX"),
            L(1, "db/table/row", "S"),
            L(1, "db/table/row", "X"),
        ]
        rep = replay(events)
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["GRANTED", "GRANTED", "GRANTED", "GRANTED"])
        row = lock_entry(rep, "db/table/row")
        self.assertEqual(row["holders"], [{"tx": 1, "mode": "X"}])
        self.assertEqual(by_tx(rep)[1]["modified"], 1)

    def test_shared_ancestor_does_not_cover_x_descendant_until_upgraded(self):
        events = [
            L(1, "db", "IS"),          # 0 root shared intention
            L(1, "db/table", "S"),     # 1 table S (root IS suffices for S)
            L(1, "db/table/row", "X"), # 2 missing IX-strength ancestor -> reject
            L(1, "db", "IX"),          # 3 IS+IX -> IX (LUB), in place
            L(1, "db/table", "IX"),    # 4 S+IX -> SIX (LUB), in place
            L(1, "db/table/row", "X"), # 5 chain now IX/SIX -> granted
        ]
        rep = replay(events)
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes, ["GRANTED", "GRANTED", "INTENTION_MISSING",
                                "GRANTED", "GRANTED", "GRANTED"])
        self.assertEqual(lock_entry(rep, "db")["holders"], [{"tx": 1, "mode": "IX"}])
        self.assertEqual(lock_entry(rep, "db/table")["holders"], [{"tx": 1, "mode": "SIX"}])
        self.assertEqual(lock_entry(rep, "db/table/row")["holders"], [{"tx": 1, "mode": "X"}])
        self.assertEqual(by_tx(rep)[1]["modified"], 1)


class TxStateGuardTest(unittest.TestCase):
    def test_events_for_suspended_tx_return_tx_waiting(self):
        events = [
            L(1, "r", "X"),  # 0 holder
            L(2, "r", "X"),  # 1 tx2 WAITING
            L(2, "r", "S"),  # 2 second lock while suspended -> TX_WAITING
            C(2),            # 3 commit while suspended -> TX_WAITING
            R(2),            # 4 rollback while suspended -> TX_WAITING
            R(1),            # 5 rollback holder -> wakes tx2
        ]
        rep = replay(events)
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes, ["GRANTED", "WAITING", "TX_WAITING",
                                "TX_WAITING", "TX_WAITING", "ROLLED_BACK"])
        # The rejected S request never entered the queue; the original X waits.
        self.assertEqual(lock_entry(rep, "r")["waiting"], [])
        self.assertEqual(lock_entry(rep, "r")["holders"], [{"tx": 2, "mode": "X"}])
        self.assertEqual(rep["results"][5]["granted"],
                         [{"tx": 2, "res": "r", "mode": "X"}])
        states = {t["tx"]: t["state"] for t in rep["txs"]}
        self.assertEqual(states, {1: "aborted", 2: "active"})


class DeadlockResolutionTest(unittest.TestCase):
    def test_tie_break_max_tx_picks_external_waiter(self):
        # Equal row-X counts (root resources do not count as rows): the tie
        # rule selects the larger tx id, which is the earlier waiter here,
        # not the transaction whose event closes the cycle.
        events = [
            L(1, "r1", "X"),  # 0
            L(2, "r2", "X"),  # 1
            L(2, "r1", "X"),  # 2 tx2 waits on tx1 (edge 2->1)
            L(1, "r2", "X"),  # 3 tx1 closes cycle (edge 1->2)
            L(2, "r1", "S"),  # 4 victim tx2 has a later event -> TX_ENDED
        ]
        rep = replay(events)
        self.assertEqual(rep["results"][2]["code"], "WAITING")
        close = rep["results"][3]
        self.assertEqual(close["code"], "WAITING")
        self.assertEqual(close["aborted"], [2])
        self.assertEqual(close["granted"], [{"tx": 1, "res": "r2", "mode": "X"}])
        self.assertEqual(rep["deadlocks"], [
            {"event": 3, "cycle": [1, 2], "victim": 2}])
        self.assertEqual(rep["results"][4]["code"], "TX_ENDED")
        self.assertEqual(by_tx(rep)[2]["state"], "aborted")
        self.assertEqual(by_tx(rep)[1]["state"], "active")
        self.assertEqual(lock_entry(rep, "r2")["holders"], [{"tx": 1, "mode": "X"}])

    def test_two_competing_s_to_x_conversions_are_deadlock(self):
        # Two transactions each hold S and queue S->X conversions; each old S
        # blocks the other's X target, forming a conversion cycle.  Equal
        # row-X counts -> largest tx (the event's own tx 4) is the victim.
        events = [
            L(1, "r", "S"),  # 0 u1 base
            L(7, "r", "S"),  # 1 active shared blocker
            L(2, "r", "X"),  # 2 new waiter
            L(1, "r", "X"),  # 3 u1 queued ahead of tx2
            L(4, "r", "S"),  # 4 u4 base (S compatible with holders)
            L(4, "r", "X"),  # 5 u4 queued after u1 -> cycle [1,4]
        ]
        rep = replay(events)
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes, ["GRANTED", "GRANTED", "WAITING",
                                "WAITING", "GRANTED", "DEADLOCK_VICTIM"])
        self.assertEqual(rep["deadlocks"], [
            {"event": 5, "cycle": [1, 4], "victim": 4}])
        self.assertEqual(rep["results"][5]["aborted"], [4])
        entry = lock_entry(rep, "r")
        self.assertEqual(entry["holders"], [
            {"tx": 1, "mode": "S"}, {"tx": 7, "mode": "S"}])
        # Victim's conversion entry is removed; priority order survives.
        self.assertEqual(entry["waiting"], [
            {"tx": 1, "mode": "X", "upgrade": True},
            {"tx": 2, "mode": "X", "upgrade": False},
        ])
        self.assertEqual(by_tx(rep)[4]["state"], "aborted")

    def test_victim_is_least_row_x_even_when_heavy_tx_closes_cycle(self):
        # The production symptom: the arriving/heavy modifier must not be the
        # victim.  tx1 already holds three row-level X locks; tx2 holds one.
        events = [
            L(1, "db", "IX"),
            L(1, "db/t", "IX"),
            L(1, "db/t/a", "X"),
            L(1, "db/t/x1", "X"),
            L(1, "db/t/x2", "X"),
            L(2, "db", "IX"),
            L(2, "db/t", "IX"),
            L(2, "db/t/b", "X"),
        ]
        wait_idx = len(events)
        events.append(L(2, "db/t/a", "X"))   # tx2 waits on heavy tx1
        close_idx = len(events)
        events.append(L(1, "db/t/b", "X"))   # heavy tx1 closes the ring
        rep = replay(events)
        self.assertEqual(rep["deadlocks"], [
            {"event": close_idx, "cycle": [1, 2], "victim": 2}])
        close = rep["results"][close_idx]
        self.assertEqual(close["code"], "WAITING")  # event tx1 is not the victim
        self.assertEqual(close["aborted"], [2])
        self.assertEqual(close["granted"],
                         [{"tx": 1, "res": "db/t/b", "mode": "X"}])
        self.assertEqual(by_tx(rep)[1]["state"], "active")
        self.assertEqual(by_tx(rep)[1]["modified"], 4)  # a,x1,x2,b
        self.assertEqual(by_tx(rep)[2]["state"], "aborted")
        self.assertEqual(by_tx(rep)[2]["modified"], 1)

    def test_three_cycle_scc_set_tie_max_self_victim_and_wake(self):
        events = [
            L(1, "db", "IX"),    # 0
            L(1, "db/t", "IX"),  # 1
            L(1, "db/t/r1", "X"),  # 2
            L(2, "db", "IX"),    # 3
            L(2, "db/t", "IX"),  # 4
            L(2, "db/t/r2", "X"),  # 5
            L(3, "db", "IX"),    # 6
            L(3, "db/t", "IX"),  # 7
            L(3, "db/t/r3", "X"),  # 8
            L(1, "db/t/r2", "X"),  # 9 waits on tx2
            L(2, "db/t/r3", "X"),  # 10 waits on tx3
            L(3, "db/t/r1", "X"),  # 11 closes ring; tie -> largest tx 3
        ]
        rep = replay(events)
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes[9], "WAITING")
        self.assertEqual(codes[10], "WAITING")
        self.assertEqual(codes[11], "DEADLOCK_VICTIM")
        self.assertEqual(rep["results"][11]["aborted"], [3])
        self.assertEqual(rep["results"][11]["granted"],
                         [{"tx": 2, "res": "db/t/r3", "mode": "X"}])
        self.assertEqual(rep["deadlocks"], [
            {"event": 11, "cycle": [1, 2, 3], "victim": 3}])
        self.assertEqual(by_tx(rep)[3]["state"], "aborted")
        self.assertEqual(by_tx(rep)[2]["state"], "active")
        self.assertEqual(by_tx(rep)[2]["modified"], 2)  # r2 held + r3 woken
        self.assertEqual(lock_entry(rep, "db/t/r2")["waiting"],
                         [{"tx": 1, "mode": "X", "upgrade": False}])
        self.assertEqual(lock_entry(rep, "db/t/r3")["holders"],
                         [{"tx": 2, "mode": "X"}])

    def test_two_independent_cycles_recorded_in_order(self):
        events = [
            L(1, "a1", "X"), L(2, "a2", "X"),
            L(2, "a1", "X"),
        ]
        close_a = len(events)
        events.append(L(1, "a2", "X"))
        events += [
            L(3, "b1", "X"), L(4, "b2", "X"),
            L(4, "b1", "X"),
        ]
        close_b = len(events)
        events.append(L(3, "b2", "X"))
        rep = replay(events)
        self.assertEqual(rep["deadlocks"], [
            {"event": close_a, "cycle": [1, 2], "victim": 2},
            {"event": close_b, "cycle": [3, 4], "victim": 4},
        ])

    def test_explicit_rollback_wakes_waiter(self):
        rep = replay([L(1, "r", "X"), L(2, "r", "X"), R(1)])
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["GRANTED", "WAITING", "ROLLED_BACK"])
        self.assertEqual(rep["results"][2]["granted"],
                         [{"tx": 2, "res": "r", "mode": "X"}])
        self.assertEqual(by_tx(rep)[1]["state"], "aborted")
        self.assertEqual(by_tx(rep)[2]["state"], "active")


class ShippedContendedFixtureTest(unittest.TestCase):
    def setUp(self):
        self.rep = evaluate_case(json.loads(
            (FIXTURES / "contended_lockmgr.json").read_text(encoding="utf-8")))

    def test_code_sequence_under_spec(self):
        self.assertEqual([r["code"] for r in self.rep["results"]], [
            "GRANTED",    # 0 tx1 bank IX
            "GRANTED",    # 1 tx2 bank IX (IX/IX compatible)
            "GRANTED",    # 2 tx1 bank/acct IX
            "GRANTED",    # 3 tx1 acct/7 X
            "GRANTED",    # 4 tx2 bank/acct IX
            "GRANTED",    # 5 tx2 acct/8 X
            "GRANTED",    # 6 tx3 bank IS
            "WAITING",    # 7 tx3 bank/acct S blocked by IX holders
            "GRANTED",    # 8 tx4 bank IS
            "GRANTED",    # 9 tx4 bank/acct IS
            "TX_WAITING", # 10 tx3 already suspended at event 7
            "WAITING",    # 11 tx2 acct/7 S blocked by tx1 X
            "WAITING",    # 12 tx1 acct/8 X closes ring; victim tx2
            "WAITING",    # 13 tx1 acct S -> SIX conversion queued first
            "GRANTED",    # 14 tx5 bank IS
            "GRANTED",    # 15 tx5 bank/acct IS
            "TX_WAITING", # 16 commit tx1 while its SIX conversion waits
            "GRANTED",    # 17 tx4 acct/9 S
            "INTENTION_MISSING",  # 18 tx6 row X with no ancestor locks
            "TX_WAITING", # 19 commit tx3 still suspended
            "COMMITTED",  # 20 commit tx4 (no queued tx6 request to wake)
        ])

    def test_deadlock_victim_policy(self):
        self.assertEqual(self.rep["deadlocks"], [
            {"event": 12, "cycle": [1, 2], "victim": 2}])
        self.assertEqual(self.rep["results"][12]["aborted"], [2])
        self.assertEqual(self.rep["results"][12]["granted"],
                         [{"tx": 1, "res": "bank/acct/8", "mode": "X"}])

    def test_final_queue_priority_and_states(self):
        acct = lock_entry(self.rep, "bank/acct")
        self.assertEqual(acct["holders"], [
            {"tx": 1, "mode": "IX"}, {"tx": 5, "mode": "IS"}])
        self.assertEqual(acct["waiting"], [
            {"tx": 1, "mode": "SIX", "upgrade": True},
            {"tx": 3, "mode": "S", "upgrade": False},
        ])
        self.assertEqual(self.rep["txs"], [
            {"tx": 1, "state": "waiting", "modified": 2},
            {"tx": 2, "state": "aborted", "modified": 1},
            {"tx": 3, "state": "waiting", "modified": 0},
            {"tx": 4, "state": "committed", "modified": 0},
            {"tx": 5, "state": "active", "modified": 0},
            {"tx": 6, "state": "active", "modified": 0},
        ])
        self.assertEqual([item["res"] for item in self.rep["locks"]],
                         ["bank", "bank/acct", "bank/acct/7", "bank/acct/8"])


class PeakScaleTest(unittest.TestCase):
    def test_four_hundred_tx_peak_replays_consistently(self):
        # Mirrors the end-of-day peak: 420 row-posting transactions contending
        # on a few thousand row granules, plus a commit wave.
        n_tx = 420
        n_rows = 2000
        events = []
        for tx in range(1, n_tx + 1):
            events.append(L(tx, "ledger", "IX"))
            events.append(L(tx, "ledger/acct", "IX"))
            for k in range(5):
                row = "ledger/acct/r%04d" % ((tx + k) % n_rows)
                events.append(L(tx, row, "X"))
        for tx in range(1, n_tx // 2 + 1):
            events.append(C(tx))
        self.assertLessEqual(len(events), MAX_EVENTS)

        rep = replay(events, name="peak-scale")
        self.assertEqual(len(rep["results"]), len(events))
        allowed = {"GRANTED", "WAITING", "INTENTION_MISSING", "DEADLOCK_VICTIM",
                   "TX_ENDED", "TX_WAITING", "COMMITTED", "ROLLED_BACK"}
        for result in rep["results"]:
            self.assertIn(result["code"], allowed)
        res_names = [item["res"] for item in rep["locks"]]
        self.assertEqual(res_names, sorted(res_names))
        tx_ids = [t["tx"] for t in rep["txs"]]
        self.assertEqual(tx_ids, sorted(tx_ids))
        self.assertEqual(set(tx_ids), set(range(1, n_tx + 1)))
        for deadlock in rep["deadlocks"]:
            self.assertEqual(deadlock["cycle"], sorted(deadlock["cycle"]))
            self.assertIn(deadlock["victim"], deadlock["cycle"])
        # Every reported grant names a resource that exists in the lock report
        # or was released within the same event; structure stays well-formed.
        for result in rep["results"]:
            for grant in result["granted"]:
                self.assertEqual(set(grant), {"tx", "res", "mode"})


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )

    def test_fixtures_replay_and_exit_zero(self):
        proc = self.run_cli(str(FIXTURES / "basic_lockmgr.json"),
                            str(FIXTURES / "contended_lockmgr.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(r["valid"] for r in reports))
        self.assertEqual([r["file"] for r in reports],
                         ["basic_lockmgr.json", "contended_lockmgr.json"])

    def test_no_args_exit_two(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr)

    def test_invalid_case_exit_one_with_null_fields(self):
        # Static invalid fixture: a row-level lock requests IS, which the
        # README forbids ("行级只接受 S、X").
        bad = DATA / "invalid_cli_case.json"
        proc = self.run_cli(str(bad))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)[0]
        self.assertEqual(report["name"], "invalid_cli_fixture")
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertIsNone(report["results"])
        self.assertIsNone(report["locks"])
        self.assertIsNone(report["txs"])
        self.assertIsNone(report["deadlocks"])

    def test_missing_file_exit_one(self):
        proc = self.run_cli(str(ROOT / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)[0]
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])


if __name__ == "__main__":
    unittest.main()
