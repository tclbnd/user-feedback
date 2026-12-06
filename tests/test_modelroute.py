import json
import subprocess
import sys
import unittest
from pathlib import Path

from modelroute import CaseError, evaluate_case
from modelroute.engine import Health, nearest_rank_p95

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def backend(id_, window=32000, price_in=100, price_out=200, priority=0, features=None):
    return {"id": id_, "context_window": window, "price_in": price_in,
            "price_out": price_out, "priority": priority, "features": features or []}


def case(events, **overrides):
    doc = {
        "name": overrides.get("name", "unit"),
        "breaker": overrides.get("breaker", {"window_ms": 10000, "min_calls": 4,
                                             "failure_rate_pct": 50, "slow_p95_ms": 1500,
                                             "open_ms": 5000, "half_open_permits": 2}),
        "backends": overrides.get("backends", [backend("a"), backend("b")]),
        "routes": overrides.get("routes", {"chat": [["a"], ["b"]]}),
        "tenants": overrides.get("tenants", [{"id": "t1", "budget": 1000}]),
        "events": events,
    }
    return doc


class BasicCaseTest(unittest.TestCase):
    def test_selected_backends(self):
        rep = load("basic_modelroute.json")
        picks = {d["id"]: d["backend"] for d in rep["decisions"]}
        self.assertEqual(picks["r1"], "swift-small")
        self.assertEqual(picks["r2"], "atlas-large")
        self.assertEqual(picks["r4"], "atlas-large")

    def test_reserved_output_counts_toward_context(self):
        # r3 needs 15000 in + 2000 reserved out: swift-small (16000) cannot fit.
        rep = load("basic_modelroute.json")
        r3 = next(d for d in rep["decisions"] if d["id"] == "r3")
        self.assertEqual(r3["backend"], "atlas-large")
        self.assertEqual(r3["skipped"], [{"backend": "swift-small", "reason": "CAPABILITY"}])

    def test_budget_is_deducted_per_tenant(self):
        rep = load("basic_modelroute.json")
        remaining = {t["id"]: t["remaining"] for t in rep["tenants"]}
        # acme: 5000 - 3 (r1) - 42 (r2); beta: 100 - 75 (r3) - 11 (r4)
        self.assertEqual(remaining, {"acme": 4955, "beta": 14})

    def test_backend_summary(self):
        rep = load("basic_modelroute.json")
        self.assertEqual(rep["transitions"], [])
        rows = {b["id"]: (b["state"], b["calls"]) for b in rep["backends"]}
        self.assertEqual(rows["swift-small"], ("CLOSED", 2))
        self.assertEqual(rows["edge-mini"], ("CLOSED", 0))

    def test_missing_backends(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "backends": [], "routes": {}, "tenants": [], "events": []})


class BurstReplayTest(unittest.TestCase):
    """Reproduce one peak-traffic round and reconcile every pick with budgets."""

    def setUp(self):
        self.rep = load("burst_modelroute.json")
        self.doc = json.loads((FIXTURES / "burst_modelroute.json").read_text(encoding="utf-8"))

    def test_selected_backends_and_skips(self):
        decisions = {d["id"]: d for d in self.rep["decisions"]}
        # b1: swift-small tripped OPEN at t=4000 (50% failures), fall back inside tier 0.
        self.assertEqual(decisions["b1"]["backend"], "atlas-large")
        self.assertEqual(decisions["b1"]["tier"], 0)
        self.assertEqual(decisions["b1"]["cost"], 24)
        self.assertEqual(decisions["b1"]["skipped"],
                         [{"backend": "swift-small", "reason": "CIRCUIT_OPEN"}])
        # OPEN expires at t=9000 (4000 + open_ms): probes are allowed again.
        self.assertEqual(decisions["b2"]["backend"], "swift-small")
        self.assertEqual(decisions["b3"]["backend"], "swift-small")
        # Both half-open permits consumed: b4 must skip swift-small and drop to tier 1.
        self.assertEqual(decisions["b4"]["backend"], "edge-mini")
        self.assertEqual(decisions["b4"]["tier"], 1)
        # t=9300 probe succeeds; the t=9400 probe is slow (1600 >= 1500) and
        # reopens the breaker. A fresh half-open round succeeds before b5/b6.
        self.assertEqual(decisions["b5"]["backend"], "swift-small")
        self.assertEqual(decisions["b6"]["backend"], "swift-small")

    def test_budget_exhaustion_codes_and_no_negative_balance(self):
        decisions = {d["id"]: d for d in self.rep["decisions"]}
        for rid in ("b7", "b9"):
            self.assertIsNone(decisions[rid]["backend"])
            self.assertEqual(decisions[rid]["code"], "BUDGET_EXCEEDED")
        # b8 spends beta's last 21 units, so b9 leaves the tenant at zero.
        self.assertEqual(decisions["b8"]["backend"], "atlas-large")
        self.assertEqual(decisions["b8"]["cost"], 21)
        remaining = {t["id"]: t["remaining"] for t in self.rep["tenants"]}
        self.assertEqual(remaining["beta"], 0)
        self.assertGreaterEqual(remaining["acme"], 0)

    def test_every_estimate_reconciles_with_tenant_balances(self):
        budgets = {t["id"]: t["budget"] for t in self.doc["tenants"]}
        spent = {tid: 0 for tid in budgets}
        for d in self.rep["decisions"]:
            event = next(e for e in self.doc["events"]
                         if e.get("type") == "route" and e.get("id") == d["id"])
            if d["backend"] is None:
                # Rejected picks never reserve balance.
                continue
            backend = next(b for b in self.doc["backends"] if b["id"] == d["backend"])
            expected = (event["input_tokens"] * backend["price_in"]
                        + event["max_tokens"] * backend["price_out"])
            # Ceiling per million, matching the engine's billing rule.
            expected = -(-expected // 1_000_000)
            self.assertEqual(d["cost"], expected)
            spent[event["tenant"]] += expected
        for tid, budget in budgets.items():
            row = next(t for t in self.rep["tenants"] if t["id"] == tid)
            self.assertEqual(row["remaining"], budget - spent[tid])

    def test_breaker_transitions_and_final_health(self):
        self.assertEqual(self.rep["transitions"], [
            {"t": 4000, "backend": "swift-small", "from": "CLOSED", "to": "OPEN"},
            {"t": 9000, "backend": "swift-small", "from": "OPEN", "to": "HALF_OPEN"},
            {"t": 9400, "backend": "swift-small", "from": "HALF_OPEN", "to": "OPEN"},
            {"t": 14400, "backend": "swift-small", "from": "OPEN", "to": "HALF_OPEN"},
            {"t": 14700, "backend": "swift-small", "from": "HALF_OPEN", "to": "CLOSED"},
        ])
        health = {b["id"]: b for b in self.rep["backends"]}
        # The HALF_OPEN -> CLOSED transition clears the window, so the final
        # snapshot carries no samples even though probes succeeded.
        self.assertEqual(health["swift-small"]["state"], "CLOSED")
        self.assertEqual(health["swift-small"]["calls"], 0)
        self.assertEqual(health["swift-small"]["failures"], 0)
        self.assertIsNone(health["swift-small"]["p95_ms"])
        for bid in ("atlas-large", "edge-mini"):
            self.assertEqual(health[bid]["state"], "CLOSED")
            self.assertEqual(health[bid]["calls"], 0)
            self.assertIsNone(health[bid]["p95_ms"])


class CircuitBreakerMechanicsTest(unittest.TestCase):
    def test_nearest_rank_p95(self):
        def samples(latencies):
            return [(i, latency, True) for i, latency in enumerate(latencies)]
        self.assertIsNone(nearest_rank_p95([]))
        # rank = ceil(0.95 * 4) = 4 -> 4th smallest = 40.
        self.assertEqual(nearest_rank_p95(samples([10, 20, 30, 40])), 40)
        # rank = ceil(0.95 * 20) = 19 -> 19th smallest (1-based) of 1..20 = 19.
        self.assertEqual(nearest_rank_p95(samples(range(1, 21))), 19)
        # rank = ceil(0.95 * 20) = 19 -> 19th smallest of 10,20,...,200 = 190.
        self.assertEqual(nearest_rank_p95(samples(range(10, 201, 10))), 190)

    def test_sliding_window_expires_old_samples(self):
        cfg = {"window_ms": 10000, "min_calls": 4, "failure_rate_pct": 50,
               "slow_p95_ms": 1500, "open_ms": 5000, "half_open_permits": 2}
        h = Health(cfg)
        log = []
        # Four failures spread across 12s: never four inside one 10s window.
        for t in (0, 4000, 8000, 12000):
            h.record({"t": t, "latency_ms": 100, "ok": False}, log, "a")
        self.assertEqual(h.state, "CLOSED")
        self.assertEqual(log, [])
        # At t=12000 only (4000, 8000, 12000) remain inside (2000, 12000].
        self.assertEqual(len(h.samples), 3)

    def test_slow_p95_opens_even_without_failures(self):
        events = [
            {"t": 1000, "type": "outcome", "backend": "a", "latency_ms": 500, "ok": True},
            {"t": 2000, "type": "outcome", "backend": "a", "latency_ms": 600, "ok": True},
            {"t": 3000, "type": "outcome", "backend": "a", "latency_ms": 700, "ok": True},
            {"t": 4000, "type": "outcome", "backend": "a", "latency_ms": 2000, "ok": True},
            {"t": 4500, "type": "route", "id": "r1", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
        ]
        # All four calls succeed, yet nearest-rank p95 (2000) hits slow_p95_ms.
        rep = evaluate_case(case(events))
        self.assertEqual(rep["transitions"][0]["to"], "OPEN")
        d = rep["decisions"][0]
        self.assertEqual(d["backend"], "b")
        self.assertEqual(d["tier"], 1)
        self.assertEqual(d["skipped"], [{"backend": "a", "reason": "CIRCUIT_OPEN"}])

    def test_outcomes_while_open_are_ignored(self):
        events = [
            {"t": 1000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            {"t": 2000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            {"t": 3000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": True},
            {"t": 4000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            {"t": 5000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": True},
        ]
        rep = evaluate_case(case(events))
        a = next(b for b in rep["backends"] if b["id"] == "a")
        self.assertEqual(a["state"], "OPEN")
        self.assertEqual(a["calls"], 0)  # window cleared on OPEN; t=5000 ignored

    def test_half_open_failure_reopens_and_success_closes(self):
        events = [
            {"t": 1000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            {"t": 2000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            {"t": 3000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            {"t": 4000, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": True},
            # t=9000: OPEN -> HALF_OPEN; first probe fails -> back to OPEN.
            {"t": 9000, "type": "route", "id": "p1", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
            {"t": 9100, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": False},
            # t=14100: OPEN -> HALF_OPEN again with two permits.
            {"t": 14100, "type": "route", "id": "p2", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
            {"t": 14150, "type": "route", "id": "p3", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
            # Third concurrent probe finds both permits consumed and falls back.
            {"t": 14180, "type": "route", "id": "p4", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
            # Two successful probe outcomes close the breaker.
            {"t": 14200, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": True},
            {"t": 14400, "type": "outcome", "backend": "a", "latency_ms": 100, "ok": True},
        ]
        rep = evaluate_case(case(events))
        self.assertEqual([(x["t"], x["from"], x["to"]) for x in rep["transitions"]], [
            (4000, "CLOSED", "OPEN"),
            (9000, "OPEN", "HALF_OPEN"),
            (9100, "HALF_OPEN", "OPEN"),
            (14100, "OPEN", "HALF_OPEN"),
            (14400, "HALF_OPEN", "CLOSED"),
        ])
        decisions = {d["id"]: d for d in rep["decisions"]}
        self.assertEqual(decisions["p2"]["backend"], "a")
        self.assertEqual(decisions["p3"]["backend"], "a")
        # p4 cannot probe "a" (permits exhausted) but the chain routes it to b.
        self.assertEqual(decisions["p4"]["backend"], "b")
        self.assertEqual(decisions["p4"]["tier"], 1)
        self.assertEqual(decisions["p4"]["skipped"],
                         [{"backend": "a", "reason": "CIRCUIT_OPEN"}])
        a = next(b for b in rep["backends"] if b["id"] == "a")
        # CLOSED transition clears the window, so no samples remain at the end.
        self.assertEqual((a["state"], a["calls"], a["failures"]), ("CLOSED", 0, 0))


class RoutingOrderTest(unittest.TestCase):
    def test_closed_first_then_cost_p95_priority_id(self):
        backends = [
            backend("z", priority=1, price_in=100, price_out=100),
            backend("a", priority=1, price_in=100, price_out=100),
        ]
        doc = case([
            {"t": 0, "type": "route", "id": "r1", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
        ], backends=backends, routes={"chat": [["z", "a"]]})
        rep = evaluate_case(doc)
        # Same state/cost/p95/priority -> id code points ascending.
        self.assertEqual(rep["decisions"][0]["backend"], "a")

    def test_cheapest_estimate_wins_within_tier(self):
        backends = [backend("cheap", price_in=10, price_out=10),
                    backend("pricey", price_in=9000, price_out=9000)]
        doc = case([
            {"t": 0, "type": "route", "id": "r1", "tenant": "t1", "route": "chat",
             "input_tokens": 1000, "max_tokens": 1000},
        ], backends=backends, routes={"chat": [["cheap", "pricey"]]})
        rep = evaluate_case(doc)
        self.assertEqual(rep["decisions"][0]["backend"], "cheap")

    def test_tiers_are_tried_in_order_and_skips_are_chain_wide(self):
        backends = [backend("primary", window=10), backend("fallback", window=32000)]
        doc = case([
            {"t": 0, "type": "route", "id": "r1", "tenant": "t1", "route": "chat",
             "input_tokens": 100, "max_tokens": 100},
        ], backends=backends, routes={"chat": [["primary"], ["fallback"]]})
        rep = evaluate_case(doc)
        d = rep["decisions"][0]
        self.assertEqual((d["backend"], d["tier"]), ("fallback", 1))
        self.assertEqual(d["skipped"], [{"backend": "primary", "reason": "CAPABILITY"}])

    def test_unaffordable_backend_is_skipped_without_charge(self):
        doc = case([
            {"t": 0, "type": "route", "id": "r1", "tenant": "poor", "route": "chat",
             "input_tokens": 1000, "max_tokens": 1000},
        ], tenants=[{"id": "poor", "budget": 0}])
        rep = evaluate_case(doc)
        d = rep["decisions"][0]
        self.assertIsNone(d["backend"])
        self.assertEqual(d["code"], "BUDGET_EXCEEDED")
        self.assertEqual({s["reason"] for s in d["skipped"]}, {"BUDGET"})
        self.assertEqual(rep["tenants"][0]["remaining"], 0)


class ValidationTest(unittest.TestCase):
    def test_booleans_are_not_accepted_as_integers(self):
        doc = case([])
        doc["backends"][0]["context_window"] = True
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_event_time_must_be_non_decreasing(self):
        doc = case([
            {"t": 10, "type": "outcome", "backend": "a", "latency_ms": 1, "ok": True},
            {"t": 9, "type": "outcome", "backend": "a", "latency_ms": 1, "ok": True},
        ])
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_unknown_breaker_key_rejected(self):
        doc = case([])
        doc["breaker"]["bogus"] = 1
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_duplicate_route_event_id_rejected(self):
        doc = case([
            {"t": 0, "type": "route", "id": "x", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
            {"t": 1, "type": "route", "id": "x", "tenant": "t1", "route": "chat",
             "input_tokens": 1, "max_tokens": 1},
        ])
        with self.assertRaises(CaseError):
            evaluate_case(doc)

    def test_unknown_feature_rejected(self):
        doc = case([])
        doc["backends"][0]["features"] = ["time_travel"]
        with self.assertRaises(CaseError):
            evaluate_case(doc)


class CliTest(unittest.TestCase):
    def test_exit_codes_and_report_shape(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "modelroute_check.py"),
             str(FIXTURES / "basic_modelroute.json"), str(FIXTURES / "burst_modelroute.json")],
            capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["file"] for r in reports],
                         ["basic_modelroute.json", "burst_modelroute.json"])
        for r in reports:
            self.assertTrue(r["valid"])
            for key in ("decisions", "transitions", "backends", "tenants"):
                self.assertIsNotNone(r[key])

    def test_no_arguments_exits_two(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "modelroute_check.py")],
            capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 2)

    def test_invalid_file_exits_one_with_error_report(self):
        bad = ROOT / "fixtures" / "_tmp_bad.json"
        bad.write_text(json.dumps({"name": "bad", "backends": [],
                                   "routes": {}, "tenants": [], "events": []}),
                       encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "modelroute_check.py"), str(bad)],
                capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)[0]
            self.assertFalse(report["valid"])
            self.assertTrue(report["error"])
            for key in ("decisions", "transitions", "backends", "tenants"):
                self.assertIsNone(report[key])
        finally:
            bad.unlink()


if __name__ == "__main__":
    unittest.main()
