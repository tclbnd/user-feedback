import json
import unittest
from pathlib import Path

from tokenbudget import (
    BudgetLedger,
    BudgetSchemaError,
    compute_usage,
    evaluate_case,
    replay_budget,
)

MODELS = {
    "pro": {"input_rate": 3000, "cached_input_rate": 500, "output_rate": 15000},
    "flat": {"input_rate": 1000, "output_rate": 2000},
}


def tree_nodes():
    return [
        {"id": "tenant", "parent_id": None, "token_limit": 1000, "cost_limit": 5000, "burst_ratio_bps": 2000},
        {"id": "workflow", "parent_id": "tenant", "token_limit": 800, "cost_limit": 4000, "burst_ratio_bps": 1000},
        {"id": "step_a", "parent_id": "workflow", "token_limit": 600, "cost_limit": 3000},
    ]


def snapshot(ledger):
    return ledger.handle({"action": "snapshot"})["nodes"]


class BasicBudgetTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_budget.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        evs = rep["results"][0]["events"]
        self.assertEqual(evs[0]["reserved_tokens"], 2000)
        self.assertEqual(evs[0]["reserved_cost"], 3000)
        self.assertEqual(evs[2]["nodes"]["tenant"]["spent_tokens"], 2000)

    def test_strict_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/strict_budget.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        evs = rep["results"][0]["events"]
        self.assertEqual(evs[0]["reserved_tokens"], 500)
        self.assertEqual(evs[0]["reserved_cost"], 2200)
        self.assertTrue(evs[1]["idempotent_replay"])
        self.assertEqual(evs[1]["res_id"], "r1")
        self.assertEqual(evs[2]["error"], "TOKEN_LIMIT_EXCEEDED")
        self.assertEqual(evs[2]["blocked_node"], "workflow")
        self.assertTrue(evs[3]["ok"])
        self.assertEqual(evs[4]["extra_tokens"], 100)
        self.assertEqual(evs[4]["extra_cost"], 1150)
        self.assertEqual(evs[4]["overrun_nodes"], ["step_a", "workflow"])
        self.assertTrue(evs[6]["already_released"])
        self.assertEqual(evs[6]["released_tokens"], 0)


class ComputeUsageTest(unittest.TestCase):
    def test_cached_tokens_not_double_counted(self):
        total, cost = compute_usage(MODELS["pro"], 1000, 200, 400)
        self.assertEqual(total, 1200)  # not 1600
        numerator = 600 * 3000 + 400 * 500 + 200 * 15000
        self.assertEqual(cost, (numerator + 999) // 1000)

    def test_exact_integer_rounding_ceils_once(self):
        pricing = {"input_rate": 1, "output_rate": 0}
        self.assertEqual(compute_usage(pricing, 1, 0), (1, 1))
        self.assertEqual(compute_usage(pricing, 1000, 0), (1000, 1))
        self.assertEqual(compute_usage(pricing, 1001, 0), (1001, 2))
        self.assertEqual(compute_usage({"input_rate": 0, "output_rate": 0}, 0, 0), (0, 0))

    def test_default_cached_rate_equals_input_rate(self):
        total, cost = compute_usage(MODELS["flat"], 500, 500, 200)
        self.assertEqual(total, 1000)
        self.assertEqual(cost, 1500)

    def test_zero_tokens(self):
        self.assertEqual(compute_usage(MODELS["flat"], 0, 0, 0), (0, 0))

    def test_large_values_stay_exact(self):
        pricing = {"input_rate": 7, "output_rate": 3}
        tokens = 10**12 + 1
        total, cost = compute_usage(pricing, tokens, tokens)
        self.assertEqual(total, 2 * tokens)
        expected = (tokens * 7 + tokens * 3 + 999) // 1000
        self.assertEqual(cost, expected)
        # A float-based implementation would already have drifted here.
        self.assertEqual(cost * 1000, expected * 1000)

    def test_schema_violations(self):
        bad = [
            (MODELS["flat"], -1, 0, 0),
            (MODELS["flat"], 0, -1, 0),
            (MODELS["flat"], 0, 0, -1),
            (MODELS["flat"], 1, 0, 2),
            (MODELS["flat"], True, 0, 0),
            (MODELS["flat"], 1.0, 0, 0),
            ({"input_rate": True, "output_rate": 0}, 1, 0, 0),
            ({"input_rate": -1, "output_rate": 0}, 1, 0, 0),
            ({"input_rate": 1}, 1, 0, 0),
            ({"input_rate": 1, "output_rate": 0, "cached_input_rate": -1}, 1, 0, 0),
            ({"input_rate": 1, "output_rate": 0, "cached_input_rate": False}, 1, 0, 0),
        ]
        for pricing, inp, out, cached in bad:
            with self.assertRaises(BudgetSchemaError):
                compute_usage(pricing, inp, out, cached)


class NodeValidationTest(unittest.TestCase):
    def test_valid_tree(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        snap = snapshot(ledger)
        self.assertEqual(set(snap), {"tenant", "workflow", "step_a"})
        for node in snap.values():
            self.assertEqual(node["reserved_tokens"], 0)
            self.assertEqual(node["spent_tokens"], 0)

    def test_invalid_topologies(self):
        cases = [
            [],
            [{"id": "a", "parent_id": None}, {"id": "a", "parent_id": None}],
            [{"id": "", "parent_id": None}],
            [{"id": "a b", "parent_id": None}],
            [{"id": "a", "parent_id": "missing"}],
            [{"id": "a", "parent_id": "a"}],
            [{"id": "a", "parent_id": "b"}, {"id": "b", "parent_id": "a"}],
            [{"id": "a", "parent_id": "b"}, {"id": "b", "parent_id": "c"}, {"id": "c", "parent_id": "a"}],
        ]
        for nodes in cases:
            with self.assertRaises(BudgetSchemaError):
                BudgetLedger(MODELS, nodes)

    def test_invalid_limits_and_burst(self):
        cases = [
            [{"id": "a", "parent_id": None, "token_limit": -1}],
            [{"id": "a", "parent_id": None, "cost_limit": -1}],
            [{"id": "a", "parent_id": None, "token_limit": True}],
            [{"id": "a", "parent_id": None, "cost_limit": 1.5}],
            [{"id": "a", "parent_id": None, "burst_ratio_bps": -1}],
            [{"id": "a", "parent_id": None, "burst_ratio_bps": 5001}],
            [{"id": "a", "parent_id": None, "burst_ratio_bps": True}],
        ]
        for nodes in cases:
            with self.assertRaises(BudgetSchemaError):
                BudgetLedger(MODELS, nodes)

    def test_invalid_models(self):
        for models in [{}, {"m": {"input_rate": 1}}, {"m": {"input_rate": 1, "output_rate": -1}}, {"m": None}]:
            with self.assertRaises(BudgetSchemaError):
                BudgetLedger(models, [{"id": "a", "parent_id": None}])


class AncestorReservationTest(unittest.TestCase):
    def reserve(self, ledger, **overrides):
        event = {
            "action": "reserve",
            "res_id": "r1",
            "node_id": "step_a",
            "model": "pro",
            "est_input_tokens": 400,
            "est_cached_input_tokens": 200,
            "est_output_tokens": 100,
        }
        event.update(overrides)
        return ledger.handle(event)

    def test_reserve_charges_every_ancestor(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        result = self.reserve(ledger)
        self.assertTrue(result["ok"])
        self.assertEqual(result["reserved_tokens"], 500)
        self.assertEqual(result["reserved_cost"], 2200)
        snap = snapshot(ledger)
        for node_id in ("tenant", "workflow", "step_a"):
            self.assertEqual(snap[node_id]["reserved_tokens"], 500)
            self.assertEqual(snap[node_id]["reserved_cost"], 2200)

    def test_ancestor_failure_is_atomic(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        # Seed a reservation directly on workflow: 500 tokens / 2200 cost.
        ledger.handle(
            {"action": "reserve", "res_id": "seed", "node_id": "workflow", "model": "pro",
             "est_input_tokens": 400, "est_cached_input_tokens": 200, "est_output_tokens": 100}
        )
        # step_a has room for 400 tokens, but workflow would reach 500+400 = 900 > 800.
        result = self.reserve(ledger, res_id="r2", est_input_tokens=350, est_output_tokens=50)
        self.assertEqual(result, {"ok": False, "error": "TOKEN_LIMIT_EXCEEDED", "blocked_node": "workflow"})
        snap = snapshot(ledger)
        for node_id in ("tenant", "workflow"):
            self.assertEqual(snap[node_id]["reserved_tokens"], 500)
            self.assertEqual(snap[node_id]["reserved_cost"], 2200)
        self.assertEqual(snap["step_a"]["reserved_tokens"], 0)
        self.assertEqual(snap["step_a"]["reserved_cost"], 0)

    def test_token_limit_checked_before_cost(self):
        nodes = [{"id": "root", "parent_id": None, "token_limit": 1, "cost_limit": 1}]
        ledger = BudgetLedger(MODELS, nodes)
        result = ledger.handle(
            {
                "action": "reserve", "res_id": "r", "node_id": "root", "model": "flat",
                "est_input_tokens": 10, "est_output_tokens": 10,
            }
        )
        self.assertEqual(result["error"], "TOKEN_LIMIT_EXCEEDED")

    def test_cost_limit_blocks(self):
        nodes = [{"id": "root", "parent_id": None, "token_limit": None, "cost_limit": 1}]
        ledger = BudgetLedger(MODELS, nodes)
        result = ledger.handle(
            {
                "action": "reserve", "res_id": "r", "node_id": "root", "model": "flat",
                "est_input_tokens": 1, "est_output_tokens": 1,
            }
        )
        self.assertEqual(result, {"ok": False, "error": "COST_LIMIT_EXCEEDED", "blocked_node": "root"})

    def test_burst_only_when_requested(self):
        nodes = [{"id": "root", "parent_id": None, "token_limit": 100, "cost_limit": None, "burst_ratio_bps": 5000}]
        ledger = BudgetLedger(MODELS, nodes)
        blocked = ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "root", "model": "flat",
             "est_input_tokens": 150, "est_output_tokens": 0}
        )
        self.assertEqual(blocked["error"], "TOKEN_LIMIT_EXCEEDED")
        allowed = ledger.handle(
            {"action": "reserve", "res_id": "r2", "node_id": "root", "model": "flat",
             "est_input_tokens": 150, "est_output_tokens": 0, "allow_burst": True}
        )
        self.assertTrue(allowed["ok"])  # effective limit 100 + 50 = 150 exactly

    def test_burst_uses_integer_floor(self):
        nodes = [{"id": "root", "parent_id": None, "token_limit": 3, "burst_ratio_bps": 3333}]
        ledger = BudgetLedger(MODELS, nodes)
        # 3 + (3 * 3333) // 10000 = 3 + 0 = 3, not 4.
        allowed = ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "root", "model": "flat",
             "est_input_tokens": 3, "est_output_tokens": 0, "allow_burst": True}
        )
        self.assertTrue(allowed["ok"])
        blocked = ledger.handle(
            {"action": "reserve", "res_id": "r2", "node_id": "root", "model": "flat",
             "est_input_tokens": 1, "est_output_tokens": 0, "allow_burst": True}
        )
        self.assertEqual(blocked["error"], "TOKEN_LIMIT_EXCEEDED")

    def test_root_blocked_after_leaf_passes(self):
        nodes = [
            {"id": "root", "parent_id": None, "token_limit": 100},
            {"id": "child", "parent_id": "root", "token_limit": 50},
        ]
        ledger = BudgetLedger(MODELS, nodes)
        ledger.handle(
            {"action": "reserve", "res_id": "seed", "node_id": "child", "model": "flat",
             "est_input_tokens": 50, "est_output_tokens": 0}
        )
        result = ledger.handle(
            {"action": "reserve", "res_id": "r2", "node_id": "child", "model": "flat",
             "est_input_tokens": 51, "est_output_tokens": 0}
        )
        # child would block first, proving bottom-up order.
        self.assertEqual(result["blocked_node"], "child")

        other = BudgetLedger({"flat": {"input_rate": 0, "output_rate": 0}}, [
            {"id": "root", "parent_id": None, "token_limit": 100},
            {"id": "child", "parent_id": "root", "token_limit": 100},
        ])
        other.handle(
            {"action": "reserve", "res_id": "seed", "node_id": "child", "model": "flat",
             "est_input_tokens": 60, "est_output_tokens": 0}
        )
        result = other.handle(
            {"action": "reserve", "res_id": "r2", "node_id": "root", "model": "flat",
             "est_input_tokens": 50, "est_output_tokens": 0}
        )
        self.assertEqual(result["blocked_node"], "root")

    def test_unlimited_node_allows_any_size(self):
        nodes = [{"id": "root", "parent_id": None}]
        ledger = BudgetLedger(MODELS, nodes)
        result = ledger.handle(
            {"action": "reserve", "res_id": "r", "node_id": "root", "model": "flat",
             "est_input_tokens": 10**6, "est_output_tokens": 10**6}
        )
        self.assertTrue(result["ok"])

    def test_duplicate_res_id_rejected(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        self.reserve(ledger)
        with self.assertRaises(BudgetSchemaError):
            ledger.handle(
                {"action": "reserve", "res_id": "r1", "node_id": "step_a", "model": "pro",
                 "est_input_tokens": 1, "est_output_tokens": 1}
            )

    def test_failed_reserve_releases_res_id_and_idempotency_key(self):
        nodes = [{"id": "root", "parent_id": None, "token_limit": 100}]
        ledger = BudgetLedger(MODELS, nodes)
        failed = ledger.handle(
            {"action": "reserve", "res_id": "r", "node_id": "root", "model": "flat",
             "est_input_tokens": 200, "est_output_tokens": 0, "idempotency_key": "k"}
        )
        self.assertFalse(failed["ok"])
        retry = ledger.handle(
            {"action": "reserve", "res_id": "r", "node_id": "root", "model": "flat",
             "est_input_tokens": 100, "est_output_tokens": 0, "idempotency_key": "k"}
        )
        self.assertTrue(retry["ok"])
        self.assertFalse(retry["idempotent_replay"])


class IdempotencyTest(unittest.TestCase):
    def test_replay_same_fingerprint(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        first = ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        before = snapshot(ledger)
        replay = ledger.handle(
            {"action": "reserve", "res_id": "r1_retry", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        self.assertEqual(replay, {
            "ok": True, "res_id": "r1", "reserved_tokens": first["reserved_tokens"],
            "reserved_cost": first["reserved_cost"], "idempotent_replay": True,
        })
        self.assertEqual(snapshot(ledger), before)

    def test_conflict_when_any_field_differs(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        before = snapshot(ledger)
        for override in (
            {"node_id": "workflow"},
            {"est_input_tokens": 101},
            {"est_output_tokens": 11},
            {"est_cached_input_tokens": 5},
            {"allow_burst": True},
        ):
            event = {"action": "reserve", "res_id": "r2", "node_id": "step_a", "model": "pro",
                     "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
            event.update(override)
            result = ledger.handle(event)
            self.assertEqual(result, {"ok": False, "error": "IDEMPOTENCY_CONFLICT"})
            self.assertEqual(snapshot(ledger), before)

    def test_replay_after_settle_returns_original_without_mutation(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        ledger.handle(
            {"action": "settle", "res_id": "r1", "actual_input_tokens": 100, "actual_output_tokens": 10}
        )
        before = snapshot(ledger)
        result = ledger.handle(
            {"action": "reserve", "res_id": "r1_retry", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        self.assertTrue(result["idempotent_replay"])
        self.assertEqual(result["res_id"], "r1")
        self.assertEqual(snapshot(ledger), before)

    def test_replay_after_release_does_not_resurrect_reservation(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        first = ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        ledger.handle({"action": "release", "res_id": "r1"})
        before = snapshot(ledger)
        replay = ledger.handle(
            {"action": "reserve", "res_id": "r1_retry", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 100, "est_output_tokens": 10, "idempotency_key": "k"}
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["reserved_tokens"], first["reserved_tokens"])
        self.assertEqual(snapshot(ledger), before)
        # Replaying must not make the released reservation settleable again.
        self.assertEqual(
            ledger.handle({"action": "settle", "res_id": "r1",
                           "actual_input_tokens": 1, "actual_output_tokens": 0}),
            {"ok": False, "error": "INVALID_STATE"},
        )


class SettleAndReleaseTest(unittest.TestCase):
    def make_ledger(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        ledger.handle(
            {"action": "reserve", "res_id": "r1", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 400, "est_cached_input_tokens": 200, "est_output_tokens": 100}
        )
        return ledger

    def test_settle_less_usage_refunds(self):
        ledger = self.make_ledger()
        result = ledger.handle(
            {"action": "settle", "res_id": "r1", "actual_input_tokens": 100,
             "actual_output_tokens": 50}
        )
        self.assertEqual(result["actual_tokens"], 150)
        self.assertEqual(result["refund_tokens"], 350)
        self.assertEqual(result["extra_tokens"], 0)
        self.assertEqual(result["refund_cost"], 2200 - 1050)
        snap = snapshot(ledger)
        for node_id in ("tenant", "workflow", "step_a"):
            self.assertEqual(snap[node_id]["reserved_tokens"], 0)
            self.assertEqual(snap[node_id]["spent_tokens"], 150)

    def test_settle_more_usage_marks_overrun_bottom_up(self):
        ledger = self.make_ledger()
        result = ledger.handle(
            {"action": "settle", "res_id": "r1", "actual_input_tokens": 450,
             "actual_cached_input_tokens": 100, "actual_output_tokens": 150}
        )
        self.assertEqual(result["extra_tokens"], 100)
        self.assertEqual(result["extra_cost"], 1150)
        self.assertEqual(result["overrun_nodes"], ["step_a"])
        snap = snapshot(ledger)
        self.assertEqual(snap["step_a"]["overrun_cost"], 350)
        self.assertEqual(snap["workflow"]["overrun_tokens"], 0)

    def test_settle_unknown_reservation(self):
        ledger = self.make_ledger()
        self.assertEqual(
            ledger.handle({"action": "settle", "res_id": "nope",
                           "actual_input_tokens": 1, "actual_output_tokens": 0}),
            {"ok": False, "error": "UNKNOWN_RESERVATION"},
        )

    def test_settle_released_is_invalid_and_double_settle_is_invalid(self):
        ledger = self.make_ledger()
        ledger.handle({"action": "release", "res_id": "r1"})
        self.assertEqual(
            ledger.handle({"action": "settle", "res_id": "r1",
                           "actual_input_tokens": 1, "actual_output_tokens": 0}),
            {"ok": False, "error": "INVALID_STATE"},
        )
        other = self.make_ledger()
        other.handle({"action": "settle", "res_id": "r1",
                      "actual_input_tokens": 1, "actual_output_tokens": 0})
        self.assertEqual(
            other.handle({"action": "settle", "res_id": "r1",
                          "actual_input_tokens": 1, "actual_output_tokens": 0}),
            {"ok": False, "error": "INVALID_STATE"},
        )

    def test_release_returns_reservation_full_chain(self):
        ledger = self.make_ledger()
        result = ledger.handle({"action": "release", "res_id": "r1"})
        self.assertEqual(result["released_tokens"], 500)
        self.assertEqual(result["released_cost"], 2200)
        self.assertFalse(result["already_released"])
        for node in snapshot(ledger).values():
            self.assertEqual(node["reserved_tokens"], 0)
            self.assertEqual(node["spent_tokens"], 0)

    def test_release_is_idempotent(self):
        ledger = self.make_ledger()
        first = ledger.handle({"action": "release", "res_id": "r1"})
        second = ledger.handle({"action": "release", "res_id": "r1"})
        self.assertTrue(second["already_released"])
        self.assertEqual(second["released_tokens"], 0)
        self.assertEqual(second["released_cost"], 0)
        self.assertEqual(first["released_tokens"], 500)

    def test_release_settled_invalid(self):
        ledger = self.make_ledger()
        ledger.handle({"action": "settle", "res_id": "r1", "actual_input_tokens": 100, "actual_output_tokens": 0})
        self.assertEqual(ledger.handle({"action": "release", "res_id": "r1"}),
                         {"ok": False, "error": "INVALID_STATE"})

    def test_release_unknown(self):
        self.assertEqual(BudgetLedger(MODELS, tree_nodes()).handle({"action": "release", "res_id": "x"}),
                         {"ok": False, "error": "UNKNOWN_RESERVATION"})


class SnapshotAndCaseTest(unittest.TestCase):
    def test_snapshot_sorted_and_null_limits(self):
        nodes = [
            {"id": "z", "parent_id": None},
            {"id": "a", "parent_id": None, "token_limit": 10, "cost_limit": 10},
        ]
        ledger = BudgetLedger(MODELS, nodes)
        snap = snapshot(ledger)
        self.assertEqual(list(snap), ["a", "z"])
        self.assertIsNone(snap["z"]["remaining_tokens"])
        self.assertIsNone(snap["z"]["remaining_cost"])
        self.assertEqual(snap["z"]["overrun_tokens"], 0)
        self.assertEqual(snap["a"]["remaining_tokens"], 10)

    def test_snapshot_remaining_is_clamped(self):
        nodes = [{"id": "a", "parent_id": None, "token_limit": 5, "cost_limit": 5}]
        ledger = BudgetLedger(MODELS, nodes)
        ledger.nodes["a"]["spent_tokens"] = 8
        ledger.nodes["a"]["spent_cost"] = 8
        snap = snapshot(ledger)["a"]
        self.assertEqual(snap["remaining_tokens"], 0)
        self.assertEqual(snap["overrun_tokens"], 3)
        self.assertEqual(snap["remaining_cost"], 0)
        self.assertEqual(snap["overrun_cost"], 3)

    def test_unsupported_action(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        with self.assertRaises(BudgetSchemaError):
            ledger.handle({"action": "bogus"})

    def test_replay_returns_op_and_events(self):
        result = replay_budget(MODELS, tree_nodes(), [{"action": "snapshot"}])
        self.assertEqual(result["op"], "replay")
        self.assertEqual(len(result["events"]), 1)

    def test_evaluate_case_validation(self):
        bad_cases = [
            None,
            {},
            {"name": "", "operations": []},
            {"name": "x", "operations": []},
            {"name": "x", "operations": [{"op": "nope"}]},
            {"name": "x", "operations": [{"op": "replay", "models": {}, "nodes": []}]},
        ]
        for payload in bad_cases:
            with self.assertRaises(BudgetSchemaError):
                evaluate_case(payload)
        good = evaluate_case({
            "name": "ok",
            "operations": [{"op": "replay", "models": MODELS, "nodes": tree_nodes(), "events": []}],
        })
        self.assertEqual(good, {"name": "ok", "valid": True,
                                "results": [{"op": "replay", "events": []}], "error": None})

    def test_event_schema_violations(self):
        ledger = BudgetLedger(MODELS, tree_nodes())
        bad_reserves = [
            {"action": "reserve", "res_id": "", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 1, "est_output_tokens": 0},
            {"action": "reserve", "res_id": "r", "node_id": "missing", "model": "pro",
             "est_input_tokens": 1, "est_output_tokens": 0},
            {"action": "reserve", "res_id": "r", "node_id": "step_a", "model": "missing",
             "est_input_tokens": 1, "est_output_tokens": 0},
            {"action": "reserve", "res_id": "r", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 1, "est_output_tokens": 0, "est_cached_input_tokens": 2},
            {"action": "reserve", "res_id": "r", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 1, "est_output_tokens": 0, "allow_burst": 1},
            {"action": "reserve", "res_id": "r", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 1, "est_output_tokens": 0, "idempotency_key": ""},
        ]
        for event in bad_reserves:
            with self.assertRaises(BudgetSchemaError):
                ledger.handle(event)

        ledger.handle(
            {"action": "reserve", "res_id": "r", "node_id": "step_a", "model": "pro",
             "est_input_tokens": 10, "est_output_tokens": 0}
        )
        bad_settles = [
            {"action": "settle", "res_id": "", "actual_input_tokens": 0, "actual_output_tokens": 0},
            {"action": "settle", "res_id": "r", "actual_input_tokens": -1, "actual_output_tokens": 0},
            {"action": "settle", "res_id": "r", "actual_input_tokens": 1, "actual_output_tokens": 0, "actual_cached_input_tokens": 2},
        ]
        for event in bad_settles:
            with self.assertRaises(BudgetSchemaError):
                ledger.handle(event)


if __name__ == "__main__":
    unittest.main()
