"""Unit tests for llmgw routing, circuit breaking, rate limiting, and billing."""
import json
import unittest
from pathlib import Path

from llmgw import (
    CircuitBreaker,
    GatewayError,
    LLMGateway,
    SlidingWindowLimiter,
    calculate_cost_pico,
    evaluate_case,
    match_route,
)

ROOT = Path(__file__).resolve().parent.parent
BILL_KEYS = ("uncached_input", "cached_input", "cache_write", "output", "reasoning")


def _tier(cap, rates):
    tier = {"up_to_prompt_tokens": cap}
    for key, rate in zip(BILL_KEYS, rates):
        tier[key + "_pico"] = rate
    return tier


def _upstream(model="m1", rates=(10, 2, 3, 4, 5), cb=None, caps=(100, None)):
    spec = {
        "provider": "p", "model": model,
        "pricing": {"tiers": [_tier(cap, rates) for cap in caps]},
    }
    if cb is not None:
        spec["circuit_breaker"] = cb
    return spec


def _config(upstreams, routes, rate_limits=None):
    cfg = {"upstreams": upstreams, "routes": routes}
    if rate_limits is not None:
        cfg["rate_limits"] = rate_limits
    return cfg


def _req(rid, ts, tenant="t", model="m", tokens=0, outcomes=None):
    return {
        "op": "request", "id": rid, "timestamp_ms": ts, "tenant": tenant,
        "model": model, "estimated_tokens": tokens,
        "outcomes": outcomes if outcomes is not None else {},
    }


def _ok(prompt=10, completion=5, **extra):
    usage = {"prompt_tokens": prompt, "completion_tokens": completion}
    usage.update(extra)
    return {"status": "ok", "usage": usage}


class BasicLLMGwTest(unittest.TestCase):
    def test_basic_exact_route_and_billing(self):
        case = json.loads((ROOT / "fixtures/basic_gateway.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["status"], 200)
        self.assertEqual(r0["upstream"], "u_main")
        self.assertEqual(r0["cost_pico"]["total"], 750_000_000)

    def test_basic_summary_totals(self):
        case = json.loads((ROOT / "fixtures/basic_gateway.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        s = rep["results"][2]
        self.assertEqual(s["op"], "summary")
        self.assertEqual(s["billing"]["total"]["total"], 1_850_000_000)
        self.assertTrue(s["billing"]["reconciled"])


class RouteMatchTest(unittest.TestCase):
    def setUp(self):
        self.routes = [
            {"pattern": "gpt-4o", "targets": [{"upstream": "exact"}]},
            {"pattern": "gpt-4*", "targets": [{"upstream": "short"}]},
            {"pattern": "gpt-4o-*", "targets": [{"upstream": "long"}]},
            {"pattern": "*", "targets": [{"upstream": "dfault"}]},
        ]

    def test_exact_beats_wildcard_and_default(self):
        self.assertEqual(match_route(self.routes, "gpt-4o")["pattern"], "gpt-4o")

    def test_longest_prefix_wins(self):
        self.assertEqual(match_route(self.routes, "gpt-4o-mini")["pattern"], "gpt-4o-*")
        self.assertEqual(match_route(self.routes, "gpt-4-turbo")["pattern"], "gpt-4*")

    def test_default_route_fallback(self):
        self.assertEqual(match_route(self.routes, "anything-else")["pattern"], "*")

    def test_no_match_returns_none(self):
        self.assertIsNone(match_route([{"pattern": "only", "targets": []}], "nope"))


class WeightedRingFailoverTest(unittest.TestCase):
    def _gateway(self):
        cfg = _config(
            {"a": _upstream(), "b": _upstream(), "c": _upstream()},
            [{"pattern": "m", "targets": [
                {"upstream": "a", "priority": 0, "weight": 2},
                {"upstream": "b", "priority": 0, "weight": 1},
                {"upstream": "c", "priority": 1, "weight": 1},
            ]}],
        )
        return LLMGateway(cfg)

    def test_ring_dedup_and_deterministic_cursor_rotation(self):
        gw = self._gateway()
        group = gw.groups[("m", 0)]
        self.assertEqual(group["ring"], ["a", "a", "b"])
        orders = [gw._attempt_order(gw.routes[0], 0) for _ in range(4)]
        self.assertEqual(orders, [["a", "b"], ["a", "b"], ["b", "a"], ["a", "b"]])
        self.assertEqual(group["cursor"], 1)

    def test_priority_failover_then_success(self):
        gw = self._gateway()
        op = _req("r1", 0, outcomes={
            "a": {"status": "error"}, "b": {"status": "error"}, "c": _ok(),
        })
        result = gw.handle_request(op)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["upstream"], "c")
        self.assertEqual([a["upstream"] for a in result["attempts"]], ["a", "b", "c"])

    def test_all_groups_fail_returns_503(self):
        gw = self._gateway()
        op = _req("r1", 0, outcomes={"a": {"status": "error"}, "b": {"status": "error"}})
        result = gw.handle_request(op)
        self.assertEqual(result["status"], 503)
        self.assertIsNone(result["cost_pico"])
        self.assertEqual({a["result"] for a in result["attempts"]}, {"error"})

    def test_missing_outcome_is_treated_as_error(self):
        gw = self._gateway()
        op = _req("r1", 0, outcomes={})  # no outcome for a/b/c at all
        result = gw.handle_request(op)
        self.assertEqual(result["status"], 503)

    def test_no_route_is_404_without_quota_consumption(self):
        cfg = _config({"a": _upstream()}, [{"pattern": "only", "targets": [{"upstream": "a"}]}])
        gw = LLMGateway(cfg)
        result = gw.handle_request(_req("r1", 0, model="other"))
        self.assertEqual(result["status"], 404)
        self.assertEqual(result["attempts"], [])


class CircuitBreakerTest(unittest.TestCase):
    def _breaker(self, **overrides):
        cfg = {
            "window_ms": 100, "min_samples": 4, "error_threshold": 0.5,
            "consecutive_failures": 2, "cooldown_ms": 50, "half_open_max_probes": 2,
        }
        cfg.update(overrides)
        return CircuitBreaker(cfg)

    def test_consecutive_failures_open_and_cooldown_skip(self):
        cb = self._breaker()
        cb.record(0, ok=False)
        self.assertEqual(cb.state, "CLOSED")
        cb.record(10, ok=False)
        self.assertEqual(cb.state, "OPEN")
        self.assertEqual(cb.opened_at_ms, 10)
        self.assertEqual(cb.consecutive_failures, 0)
        self.assertEqual(cb.allow(20), (False, "skipped_circuit_open"))
        self.assertEqual(cb.allow(59), (False, "skipped_circuit_open"))  # 49ms < 50ms cooldown

    def test_half_open_probe_reopens_on_error(self):
        cb = self._breaker()
        cb.record(0, ok=False)
        cb.record(1, ok=False)
        allowed, reason = cb.allow(51)  # cooldown elapsed -> HALF_OPEN probe
        self.assertTrue(allowed)
        self.assertIsNone(reason)
        self.assertEqual(cb.state, "HALF_OPEN")
        self.assertEqual(cb.half_open_probes, 1)
        cb.record(51, ok=False)
        self.assertEqual(cb.state, "OPEN")
        self.assertEqual(cb.opened_at_ms, 51)
        self.assertEqual(cb.window, [])

    def test_half_open_probe_limit_and_recovery_to_closed(self):
        cb = self._breaker()
        cb.record(0, ok=False)
        cb.record(1, ok=False)
        self.assertTrue(cb.allow(51)[0])   # probe 1
        self.assertTrue(cb.allow(52)[0])   # probe 2
        self.assertEqual(cb.allow(53), (False, "skipped_half_open_limit"))
        cb.record(51, ok=True)
        self.assertEqual(cb.state, "HALF_OPEN")
        cb.record(52, ok=True)
        self.assertEqual(cb.state, "CLOSED")
        self.assertEqual(cb.consecutive_failures, 0)
        self.assertEqual(cb.window, [])

    def test_single_probe_closes_on_first_success(self):
        cb = self._breaker(half_open_max_probes=1, consecutive_failures=1)
        cb.record(0, ok=False)
        self.assertEqual(cb.state, "OPEN")
        self.assertTrue(cb.allow(50)[0])
        cb.record(50, ok=True)
        self.assertEqual(cb.state, "CLOSED")

    def test_error_ratio_trips_after_min_samples(self):
        cb = self._breaker(consecutive_failures=10)
        cb.record(0, ok=True)
        cb.record(1, ok=True)
        cb.record(2, ok=False)
        self.assertEqual(cb.state, "CLOSED")  # only 3 samples < min_samples 4
        cb.record(3, ok=False)                # 2/4 = 0.5 >= threshold
        self.assertEqual(cb.state, "OPEN")

    def test_window_boundary_pruning_ts_equals_cutoff(self):
        cb = self._breaker(min_samples=10, error_threshold=1.0, consecutive_failures=10)
        cb.record(0, ok=False)
        cb.record(50, ok=False)
        cb.record(100, ok=True)  # cutoff=0: ts=0 expired (ts <= now-window), ts=50 retained
        self.assertEqual(len(cb.window), 2)
        self.assertEqual(cb.consecutive_failures, 0)

    def test_snapshot_reflects_cooldown_without_mutation(self):
        cb = self._breaker()
        cb.record(0, ok=False)
        cb.record(1, ok=False)
        self.assertEqual(cb.snapshot(50)["state"], "OPEN")
        self.assertEqual(cb.snapshot(51)["state"], "HALF_OPEN")
        self.assertEqual(cb.snapshot(51)["consecutive_failures"], 0)
        self.assertEqual(cb.state, "OPEN")  # snapshot must not mutate the breaker


class SlidingWindowLimiterTest(unittest.TestCase):
    def test_rule_priority_tenant_exact_model_exact_prefix_default(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "*", "model": "*", "window_ms": 1000, "rpm": 100},
            {"tenant": "vip", "model": "gpt-4*", "window_ms": 1000, "rpm": 2},
            {"tenant": "vip", "model": "gpt-4o", "window_ms": 1000, "rpm": 5},
        ])
        self.assertEqual(limiter._match_rule("vip", "gpt-4o")["rpm"], 5)
        self.assertEqual(limiter._match_rule("vip", "gpt-4-turbo")["rpm"], 2)
        self.assertEqual(limiter._match_rule("free", "anything")["rpm"], 100)

    def test_longest_prefix_rule_wins(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "*", "model": "gpt*", "window_ms": 10, "rpm": 1},
            {"tenant": "*", "model": "gpt-4*", "window_ms": 10, "rpm": 2},
        ])
        self.assertEqual(limiter._match_rule("t", "gpt-4o")["rpm"], 2)

    def test_rpm_breach_retry_and_rejected_not_stored(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "t", "model": "m", "window_ms": 1000, "rpm": 2},
        ])
        self.assertTrue(limiter.check_and_consume(0, "t", "m", 10)[0])
        self.assertTrue(limiter.check_and_consume(500, "t", "m", 10)[0])
        allowed, exceeded, retry = limiter.check_and_consume(900, "t", "m", 10)
        self.assertFalse(allowed)
        self.assertEqual(exceeded, "rpm")
        self.assertEqual(retry, 100)  # 0 + 1000 - 900
        # After the oldest event leaves the window, the rejected request never occupied a slot.
        allowed2, _, _ = limiter.check_and_consume(1001, "t", "m", 10)
        self.assertTrue(allowed2)

    def test_tpm_breach_uses_chronological_drop_retry(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "t", "model": "m", "window_ms": 1000, "tpm": 100},
        ])
        self.assertTrue(limiter.check_and_consume(0, "t", "m", 60)[0])
        self.assertTrue(limiter.check_and_consume(100, "t", "m", 30)[0])
        allowed, exceeded, retry = limiter.check_and_consume(200, "t", "m", 20)
        self.assertFalse(allowed)
        self.assertEqual(exceeded, "tpm")
        # Drop (ts=0, 60): remaining 30 + 20 <= 100; retry = 0 + 1000 - 200.
        self.assertEqual(retry, 800)
        # Rejection is not recorded: an identical immediate request is rejected identically.
        self.assertFalse(limiter.check_and_consume(200, "t", "m", 20)[0])

    def test_tpm_request_larger_than_cap_returns_full_window(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "t", "model": "m", "window_ms": 1000, "tpm": 100},
        ])
        self.assertTrue(limiter.check_and_consume(0, "t", "m", 10)[0])
        allowed, exceeded, retry = limiter.check_and_consume(100, "t", "m", 500)
        self.assertFalse(allowed)
        self.assertEqual(exceeded, "tpm")
        self.assertEqual(retry, 1000)

    def test_combined_rpm_tpm_breach_uses_max_retry(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "t", "model": "m", "window_ms": 1000, "rpm": 1, "tpm": 100},
        ])
        self.assertTrue(limiter.check_and_consume(0, "t", "m", 90)[0])
        allowed, exceeded, retry = limiter.check_and_consume(100, "t", "m", 50)
        self.assertFalse(allowed)
        self.assertEqual(exceeded, "rpm+tpm")
        self.assertEqual(retry, 900)

    def test_events_at_exact_window_boundary_expire(self):
        limiter = SlidingWindowLimiter([
            {"tenant": "t", "model": "m", "window_ms": 1000, "rpm": 1},
        ])
        self.assertTrue(limiter.check_and_consume(0, "t", "m", 1)[0])
        # ts=0 is expired at now=1000 (ts <= now - window_ms).
        self.assertTrue(limiter.check_and_consume(1000, "t", "m", 1)[0])


class BillingTest(unittest.TestCase):
    def setUp(self):
        self.tiers = [
            _tier(100, (10, 2, 3, 4, 5)),
            _tier(None, (20, 4, 6, 8, 10)),
        ]

    def test_five_dimension_split_and_integer_identity(self):
        usage = {
            "prompt_tokens": 50, "cached_input_tokens": 20, "cache_write_tokens": 5,
            "completion_tokens": 30, "reasoning_tokens": 10,
        }
        idx, tokens, cost = calculate_cost_pico(self.tiers, usage)
        self.assertEqual(idx, 0)
        self.assertEqual(tokens, {
            "uncached_input": 25, "cached_input": 20, "cache_write": 5,
            "output": 20, "reasoning": 10,
        })
        self.assertEqual(tokens["uncached_input"] + tokens["cached_input"] + tokens["cache_write"], 50)
        self.assertEqual(tokens["output"] + tokens["reasoning"], 30)
        self.assertEqual(cost, {
            "uncached_input": 250, "cached_input": 40, "cache_write": 15,
            "output": 80, "reasoning": 50, "total": 435,
        })
        self.assertEqual(cost["total"], sum(cost[k] for k in BILL_KEYS))

    def test_tier_selection_uses_prompt_tokens(self):
        usage = {"prompt_tokens": 101, "completion_tokens": 0}
        idx, _tokens, cost = calculate_cost_pico(self.tiers, usage)
        self.assertEqual(idx, 1)
        self.assertEqual(cost["uncached_input"], 2020)

    def test_illegal_usage_ratios_are_rejected(self):
        with self.assertRaises(GatewayError):
            calculate_cost_pico(self.tiers, {
                "prompt_tokens": 10, "completion_tokens": 5,
                "cached_input_tokens": 8, "cache_write_tokens": 3,
            })
        with self.assertRaises(GatewayError):
            calculate_cost_pico(self.tiers, {
                "prompt_tokens": 10, "completion_tokens": 5, "reasoning_tokens": 6,
            })

    def test_boolean_and_negative_usage_rejected(self):
        with self.assertRaises(GatewayError):
            calculate_cost_pico(self.tiers, {"prompt_tokens": True, "completion_tokens": 1})
        with self.assertRaises(GatewayError):
            calculate_cost_pico(self.tiers, {"prompt_tokens": -1, "completion_tokens": 1})

    def test_default_optional_dimensions_are_zero(self):
        _idx, tokens, cost = calculate_cost_pico(self.tiers, {"prompt_tokens": 3, "completion_tokens": 2})
        self.assertEqual(tokens["cached_input"], 0)
        self.assertEqual(tokens["cache_write"], 0)
        self.assertEqual(tokens["reasoning"], 0)
        self.assertEqual(cost["total"], 3 * 10 + 2 * 4)


class GatewayReconciliationTest(unittest.TestCase):
    def test_tenant_and_upstream_aggregation_identity(self):
        cfg = _config(
            {
                "a": _upstream(rates=(10, 2, 3, 4, 5)),
                "b": _upstream(rates=(7, 1, 2, 9, 11)),
            },
            [{"pattern": "*", "targets": [{"upstream": "a"}, {"upstream": "b"}]}],
        )
        gw = LLMGateway(cfg)
        ops = [
            _req("r1", 0, tenant="t1", outcomes={"a": _ok(10, 5, cached_input_tokens=2)}),
            _req("r2", 1, tenant="t2", outcomes={"a": _ok(4, 3, cache_write_tokens=1)}),
            _req("r3", 2, tenant="t1", outcomes={"b": _ok(8, 2, reasoning_tokens=1)}),
        ]
        for op in ops:
            self.assertEqual(gw.handle_request(op)["status"], 200)
        summary = gw.summary(3)
        billing = summary["billing"]
        self.assertTrue(billing["reconciled"])
        # Total identity across all three views, dimension by dimension as well as in aggregate.
        for key in BILL_KEYS + ("total",):
            tenant_sum = sum(v[key] for v in billing["by_tenant"].values())
            upstream_sum = sum(v[key] for v in billing["by_upstream"].values())
            self.assertEqual(tenant_sum, billing["total"][key])
            self.assertEqual(upstream_sum, billing["total"][key])
        # Only successful requests are billed: an error adds nothing.
        before = dict(gw.total_bill)
        gw.handle_request(_req("r4", 3, tenant="t1", outcomes={"a": {"status": "error"}}))
        self.assertEqual(gw.total_bill, before)

    def test_rejected_request_is_neither_billed_nor_routed(self):
        cfg = _config(
            {"a": _upstream()},
            [{"pattern": "m", "targets": [{"upstream": "a"}]}],
            rate_limits=[{"tenant": "*", "model": "*", "window_ms": 1000, "rpm": 1}],
        )
        gw = LLMGateway(cfg)
        first = gw.handle_request(_req("r1", 0, model="m", tokens=1, outcomes={"a": _ok()}))
        second = gw.handle_request(_req("r2", 10, model="m", tokens=1, outcomes={"a": _ok()}))
        self.assertEqual(first["status"], 200)
        self.assertEqual(second["status"], 429)
        self.assertEqual(second["attempts"], [])
        summary = gw.summary(10)
        self.assertEqual(summary["billing"]["total"], first["cost_pico"])


class StrictFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        case = json.loads((ROOT / "fixtures/strict_gateway.json").read_text(encoding="utf-8"))
        cls.rep = evaluate_case(case)
        cls.by_id = {r["id"]: r for r in cls.rep["results"] if r.get("op") == "request"}

    def test_fixture_is_valid(self):
        self.assertTrue(self.rep["valid"], msg=self.rep["error"])

    def test_match_order_and_weighted_routing(self):
        self.assertEqual(self.by_id["q0"]["route"], "gpt-4*")
        self.assertEqual(self.by_id["q0"]["upstream"], "u_a")
        self.assertEqual(self.by_id["q2"]["upstream"], "u_b")  # ring rotation [a,a,b]
        self.assertEqual(self.by_id["q3"]["route"], "gpt-4o-mini")  # exact beats wildcard
        self.assertEqual(self.by_id["q12"]["route"], "*")           # default fallback

    def test_rate_limit_429_with_retry_and_no_billing(self):
        q5 = self.by_id["q5"]
        self.assertEqual(q5["status"], 429)
        self.assertEqual(q5["limit_exceeded"], "rpm")
        self.assertEqual(q5["retry_after_ms"], 500)
        self.assertIsNone(q5["cost_pico"])

    def test_circuit_opening_failover_skip_and_probe_recovery(self):
        self.assertEqual(self.by_id["q7"]["attempts"][0]["circuit_state"], "CLOSED")
        self.assertEqual(self.by_id["q8"]["attempts"][0]["circuit_state"], "OPEN")
        q9 = self.by_id["q9"]
        self.assertEqual([a["result"] for a in q9["attempts"]],
                         ["error", "skipped_circuit_open", "ok"])
        self.assertEqual(q9["upstream"], "u_fallback")
        self.assertEqual(self.by_id["q10"]["attempts"][0]["circuit_state"], "HALF_OPEN")
        self.assertEqual(self.by_id["q11"]["attempts"][0]["circuit_state"], "CLOSED")

    def test_tiered_five_dimension_billing_totals(self):
        q0 = self.by_id["q0"]
        self.assertEqual(q0["tier_index"], 0)
        self.assertEqual(q0["tokens"], {
            "uncached_input": 350, "cached_input": 100, "cache_write": 50,
            "output": 140, "reasoning": 60,
        })
        self.assertEqual(q0["cost_pico"]["total"], 1_357_500_000)
        self.assertEqual(self.by_id["q1"]["tier_index"], 1)  # prompt 1500 > 1000

    def test_summary_circuits_and_reconciled_billing(self):
        summary = self.rep["results"][-1]
        self.assertEqual(summary["op"], "summary")
        self.assertEqual(summary["circuits"]["u_a"]["state"], "CLOSED")
        self.assertEqual(summary["circuits"]["u_b"]["consecutive_failures"], 1)
        billing = summary["billing"]
        self.assertTrue(billing["reconciled"])
        self.assertEqual(billing["total"]["total"], 8_437_500_000)
        self.assertEqual(billing["by_tenant"]["free"]["total"], 870_000_000)
        self.assertEqual(billing["by_tenant"]["vip"]["total"], 7_567_500_000)
        self.assertEqual(billing["by_upstream"]["u_a"]["total"], 4_767_500_000)
        self.assertEqual(billing["by_upstream"]["u_b"]["total"], 2_110_000_000)
        self.assertEqual(billing["by_upstream"]["u_fallback"]["total"], 1_560_000_000)
        for key in BILL_KEYS + ("total",):
            tenant_sum = sum(v[key] for v in billing["by_tenant"].values())
            upstream_sum = sum(v[key] for v in billing["by_upstream"].values())
            self.assertEqual(tenant_sum, billing["total"][key])
            self.assertEqual(upstream_sum, billing["total"][key])


class ValidationTest(unittest.TestCase):
    def _case(self, config=None, operations=None):
        return {
            "config": config if config is not None else _config(
                {"a": _upstream()}, [{"pattern": "*", "targets": [{"upstream": "a"}]}]
            ),
            "operations": operations if operations is not None else [
                _req("r1", 0, outcomes={"a": _ok()}),
            ],
        }

    def test_invalid_patterns_rejected(self):
        cfg = _config({"a": _upstream()}, [{"pattern": "gpt*4", "targets": [{"upstream": "a"}]}])
        self.assertFalse(evaluate_case(self._case(cfg))["valid"])

    def test_backward_timestamp_rejected(self):
        case = self._case(operations=[_req("r1", 10, outcomes={"a": _ok()}),
                                      _req("r2", 9, outcomes={"a": _ok()})])
        self.assertFalse(evaluate_case(case)["valid"])

    def test_boolean_timestamp_rejected(self):
        case = self._case(operations=[{
            "op": "request", "id": "r1", "timestamp_ms": True, "tenant": "t",
            "model": "m", "estimated_tokens": 0, "outcomes": {"a": _ok()},
        }])
        self.assertFalse(evaluate_case(case)["valid"])

    def test_duplicate_request_id_rejected(self):
        case = self._case(operations=[
            _req("r1", 0, outcomes={"a": _ok()}),
            _req("r1", 1, outcomes={"a": _ok()}),
        ])
        self.assertFalse(evaluate_case(case)["valid"])

    def test_unknown_target_upstream_rejected(self):
        cfg = _config({"a": _upstream()}, [{"pattern": "*", "targets": [{"upstream": "ghost"}]}])
        self.assertFalse(evaluate_case(self._case(cfg))["valid"])

    def test_tier_caps_must_strictly_increase_and_end_null(self):
        bad_upstream = _upstream(caps=(100, 50))
        cfg = _config({"a": bad_upstream}, [{"pattern": "*", "targets": [{"upstream": "a"}]}])
        self.assertFalse(evaluate_case(self._case(cfg))["valid"])

    def test_rate_limit_requires_rpm_or_tpm(self):
        cfg = _config(
            {"a": _upstream()}, [{"pattern": "*", "targets": [{"upstream": "a"}]}],
            rate_limits=[{"tenant": "*", "model": "*", "window_ms": 1000}],
        )
        self.assertFalse(evaluate_case(self._case(cfg))["valid"])


if __name__ == "__main__":
    unittest.main()
