"""Unit tests for otelgenai."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from otelgenai import (
    TraceError,
    analyze_trace_case,
    normalize_tracestate,
    parse_traceparent,
)

ROOT = Path(__file__).resolve().parents[1]
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


def make_case(spans, pricing=None, traceparent=None, tracestate=None):
    return {
        "name": "case",
        "traceparent": traceparent
        or "00-%s-00f067aa0ba902b7-01" % TRACE_ID,
        "tracestate": tracestate,
        "pricing": pricing or {},
        "spans": spans,
    }


def span(span_id, parent_id=None, trace_id=TRACE_ID, status="OK", name="agent", model=None, **usage):
    attrs = {"gen_ai.agent.name": name}
    if model is not None:
        attrs["gen_ai.request.model"] = model
    for key, value in usage.items():
        attrs["gen_ai.usage.%s" % key] = value
    return {
        "span_id": span_id,
        "parent_span_id": parent_id,
        "trace_id": trace_id,
        "name": name,
        "status": status,
        "attributes": attrs,
    }


class TestTraceparent(unittest.TestCase):
    VALID = "00-%s-00f067aa0ba902b7-01" % TRACE_ID

    def test_valid_version_00(self):
        tc = parse_traceparent(self.VALID)
        self.assertEqual(tc["version"], "00")
        self.assertEqual(tc["trace_id"], TRACE_ID)
        self.assertEqual(tc["parent_id"], "00f067aa0ba902b7")
        self.assertEqual(tc["trace_flags"], "01")
        self.assertTrue(tc["sampled"])
        self.assertIsNone(tc["extra"])

    def test_unsampled_flag(self):
        tc = parse_traceparent("00-%s-00f067aa0ba902b7-00" % TRACE_ID)
        self.assertFalse(tc["sampled"])
        self.assertEqual(tc["trace_flags"], "00")

    def test_version_01_allows_extra(self):
        tc = parse_traceparent("01-%s-00f067aa0ba902b7-01-ext=v2" % TRACE_ID)
        self.assertEqual(tc["version"], "01")
        self.assertEqual(tc["extra"], "ext=v2")

    def test_uppercase_hex_rejected(self):
        for raw in (
            "00-%s-00F067AA0BA902B7-01" % TRACE_ID,
            "00-%s-00f067aa0ba902b7-01" % TRACE_ID.upper(),
            "0A-%s-00f067aa0ba902b7-01" % TRACE_ID,
        ):
            with self.assertRaises(TraceError):
                parse_traceparent(raw)

    def test_all_zero_identifiers_rejected(self):
        with self.assertRaises(TraceError):
            parse_traceparent("00-%s-00f067aa0ba902b7-01" % ("0" * 32))
        with self.assertRaises(TraceError):
            parse_traceparent("00-%s-%s-01" % (TRACE_ID, "0" * 16))

    def test_reserved_version_ff_rejected(self):
        with self.assertRaises(TraceError):
            parse_traceparent("ff-%s-00f067aa0ba902b7-01" % TRACE_ID)

    def test_version_00_with_extra_rejected(self):
        with self.assertRaises(TraceError):
            parse_traceparent("00-%s-00f067aa0ba902b7-01-extra" % TRACE_ID)

    def test_malformed_values_rejected(self):
        for raw in (
            "00-%s-00f067aa0ba902b7" % TRACE_ID,
            "00-%s-00f067aa0ba902b7-01x" % TRACE_ID,
            "00-xyz-00f067aa0ba902b7-01",
            "",
            None,
            123,
        ):
            with self.assertRaises(TraceError):
                parse_traceparent(raw)


class TestTracestate(unittest.TestCase):
    def test_parse_and_ignore_empty_members(self):
        serialized, entries = normalize_tracestate(
            [" 00tenant@sys-a=tok1 , , congo=first ", "rojo=r0"]
        )
        self.assertEqual(
            serialized, "00tenant@sys-a=tok1,congo=first,rojo=r0"
        )
        self.assertEqual(
            entries,
            [["00tenant@sys-a", "tok1"], ["congo", "first"], ["rojo", "r0"]],
        )

    def test_updates_replace_append_and_delete(self):
        _, entries = normalize_tracestate(
            "a=1,b=2",
            [
                {"key": "b", "value": "9"},
                {"key": "c", "value": "3"},
                {"key": "a", "value": None},
            ],
        )
        self.assertEqual(entries, [["b", "9"], ["c", "3"]])

    def test_duplicate_key_rejected(self):
        with self.assertRaises(TraceError):
            normalize_tracestate("a=1,a=2")
        with self.assertRaises(TraceError):
            normalize_tracestate(["a=1", "a=2"])

    def test_member_limit(self):
        thirty_two = ",".join("k%d=v" % i for i in range(32))
        _, entries = normalize_tracestate(thirty_two)
        self.assertEqual(len(entries), 32)
        too_many = ",".join("k%d=v" % i for i in range(33))
        with self.assertRaises(TraceError):
            normalize_tracestate(too_many)
        with self.assertRaises(TraceError):
            normalize_tracestate(thirty_two, [{"key": "extra", "value": "v"}])

    def test_invalid_grammar_rejected(self):
        for raw in (
            "Congo=1",
            "a b=1",
            "a=1=2",
            "=1",
            "a",
            "@=1",
            "a@=1",
        ):
            with self.assertRaises(TraceError):
                normalize_tracestate(raw)
        with self.assertRaises(TraceError):
            normalize_tracestate("a=1", [{"key": "Bad", "value": "v"}])
        with self.assertRaises(TraceError):
            normalize_tracestate("a=1", [{"key": "b", "value": "b=c"}])

    def test_wrong_types_rejected(self):
        for raw in (123, {"a": "1"}, [123]):
            with self.assertRaises(TraceError):
                normalize_tracestate(raw)


class TestSpanTree(unittest.TestCase):
    def assert_invalid(self, case):
        with self.assertRaises(TraceError):
            analyze_trace_case(case)

    def test_cycle_rejected(self):
        spans = [
            span("a000000000000001", "b000000000000002"),
            span("b000000000000002", "a000000000000001"),
        ]
        self.assert_invalid(make_case(spans))

    def test_self_parent_rejected(self):
        self.assert_invalid(make_case([span("a000000000000001", "a000000000000001")]))

    def test_orphan_rejected(self):
        self.assert_invalid(make_case([span("a000000000000001", "dead000000000002")]))

    def test_multiple_roots_rejected(self):
        self.assert_invalid(
            make_case(
                [
                    span("a000000000000001"),
                    span("b000000000000002"),
                ]
            )
        )

    def test_cross_trace_span_rejected(self):
        self.assert_invalid(
            make_case(
                [
                    span("a000000000000001"),
                    span(
                        "b000000000000002",
                        "a000000000000001",
                        trace_id="aa" * 16,
                    ),
                ]
            )
        )

    def test_duplicate_span_id_rejected(self):
        self.assert_invalid(
            make_case(
                [
                    span("a000000000000001"),
                    span("a000000000000001", "a000000000000001"),
                ]
            )
        )

    def test_zero_span_id_rejected(self):
        self.assert_invalid(make_case([span("0" * 16)]))
        self.assert_invalid(
            make_case(
                [
                    span("a000000000000001"),
                    span("b000000000000002", "0" * 16),
                ]
            )
        )

    def test_empty_spans_rejected(self):
        self.assert_invalid(make_case([]))

    def test_out_of_order_tree_still_resolves(self):
        spans = [
            span("c000000000000003", "b000000000000002"),
            span("a000000000000001"),
            span("b000000000000002", "a000000000000001"),
        ]
        res = analyze_trace_case(make_case(spans))
        self.assertTrue(res["valid"])
        self.assertEqual(res["root_span_id"], "a000000000000001")
        by_id = {s["span_id"]: s for s in res["spans"]}
        self.assertEqual(by_id["a000000000000001"]["children"], ["b000000000000002"])
        self.assertEqual(by_id["a000000000000001"]["depth"], 0)
        self.assertEqual(by_id["b000000000000002"]["depth"], 1)
        self.assertEqual(by_id["c000000000000003"]["depth"], 2)


class TestCost(unittest.TestCase):
    PRICING = {
        "m": {
            "input_per_m": 10_000_000,
            "cache_read_per_m": 1_000_000,
            "cache_write_per_m": 2_000_000,
            "output_per_m": 5_000_000,
        }
    }

    def test_cached_tokens_not_billed_twice(self):
        res = analyze_trace_case(
            make_case(
                [
                    span(
                        "a000000000000001",
                        model="m",
                        input_tokens=1000,
                        cache_read_input_tokens=800,
                        output_tokens=0,
                    )
                ],
                self.PRICING,
            )
        )
        s = res["spans"][0]
        self.assertEqual(s["uncached_input_tokens"], 200)
        self.assertEqual(s["cache_read_tokens"], 800)
        # 200 * 10M + 800 * 1M = 2.8e9 pico -> 2800 micro
        self.assertEqual(s["self_cost_micro_usd"], 2800)
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 2800)

    def test_failed_retry_cost_retained(self):
        res = analyze_trace_case(
            make_case(
                [
                    span("a000000000000001", model="m", input_tokens=100, output_tokens=10),
                    span(
                        "b000000000000002",
                        "a000000000000001",
                        model="m",
                        status="ERROR",
                        input_tokens=100,
                        output_tokens=10,
                        name="retry",
                    ),
                ],
                self.PRICING,
            )
        )
        failed = [s for s in res["spans"] if s["status"] == "ERROR"][0]
        self.assertEqual(failed["self_cost_micro_usd"], 1050)
        self.assertEqual(res["totals"]["failed_cost_micro_usd"], 1050)
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 2100)
        self.assertEqual(res["totals"]["failed_cost_bps"], 5000)
        agent = [a for a in res["agents"] if a["agent"] == "retry"][0]
        self.assertEqual(agent["failed_cost_micro_usd"], 1050)

    def test_integer_rounding_has_no_float_drift(self):
        # 333333 tokens * 3 micro/M = 999999 pico -> rounds to 1 micro.
        res = analyze_trace_case(
            make_case(
                [span("a000000000000001", model="m", input_tokens=333333)],
                {"m": {"input_per_m": 3}},
            )
        )
        self.assertEqual(res["spans"][0]["self_cost_micro_usd"], 1)

    def test_aggregate_sums_exact_pico_before_rounding(self):
        # Four spans of 125000 pico each = 500000 pico, rounds to 1 micro;
        # per-span rounding would wrongly yield 0.
        spans = [
            span(
                "%016x" % (0x100 + i),
                None if i == 0 else "%016x" % (0x100 + i - 1),
                model="m",
                input_tokens=0,
                output_tokens=1,
            )
            for i in range(4)
        ]
        res = analyze_trace_case(make_case(spans, {"m": {"output_per_m": 125000}}))
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 1)
        self.assertEqual(
            res["spans"][0]["subtree_cost_micro_usd"], 1
        )

    def test_zero_total_has_zero_bps(self):
        res = analyze_trace_case(make_case([span("a000000000000001", model="m")]))
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 0)
        self.assertEqual(res["totals"]["failed_cost_bps"], 0)

    def test_cache_tokens_exceeding_input_rejected(self):
        with self.assertRaises(TraceError):
            analyze_trace_case(
                make_case(
                    [
                        span(
                            "a000000000000001",
                            model="m",
                            input_tokens=10,
                            cache_read_input_tokens=20,
                        )
                    ],
                    self.PRICING,
                )
            )

    def test_negative_and_non_integer_usage_rejected(self):
        for usage in ({"input_tokens": -1}, {"input_tokens": 1.5}, {"input_tokens": True}):
            with self.assertRaises(TraceError):
                analyze_trace_case(
                    make_case([span("a000000000000001", model="m", **usage)], self.PRICING)
                )

    def test_missing_pricing_yields_zero(self):
        res = analyze_trace_case(make_case([span("a000000000000001", model="unknown",
                                                 input_tokens=100)]))
        self.assertEqual(res["spans"][0]["self_cost_micro_usd"], 0)


class TestFixturesAndCli(unittest.TestCase):
    def test_basic_agent_trace_and_cost(self):
        payload = json.loads((ROOT / "fixtures" / "basic_agent.json").read_text(encoding="utf-8"))
        res = analyze_trace_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["root_span_id"], "00f067aa0ba902b7")
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 63000)
        self.assertEqual(res["totals"]["failed_span_count"], 0)

    def test_multi_agent_cache_trace(self):
        payload = json.loads(
            (ROOT / "fixtures" / "multi_agent_cache.json").read_text(encoding="utf-8")
        )
        res = analyze_trace_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["trace_context"]["version"], "01")
        self.assertEqual(res["trace_context"]["extra"], "ext=v2")
        self.assertEqual(
            res["trace_context"]["tracestate"],
            "00tenant@sys-a=tok1,congo=second,rojo=r0,123@gw=edge_9",
        )
        self.assertEqual(res["root_span_id"], "a000000000000001")
        by_id = {s["span_id"]: s for s in res["spans"]}
        self.assertEqual(by_id["a000000000000001"]["uncached_input_tokens"], 5000)
        self.assertEqual(by_id["c000000000000004"]["status"], "ERROR")
        self.assertEqual(by_id["c000000000000004"]["self_cost_micro_usd"], 1200)
        self.assertEqual(res["totals"]["total_cost_micro_usd"], 151200)
        self.assertEqual(res["totals"]["failed_cost_micro_usd"], 1200)
        self.assertEqual(res["totals"]["failed_cost_bps"], 79)

    def test_cli_outputs_json_array(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "genai_trace.py"), "fixtures/basic_agent.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        self.assertEqual(data[0]["name"], "basic_agent")

    def test_cli_invalid_case_exits_one_with_contract(self):
        case = make_case([span("a000000000000001", "b000000000000002")])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "orphan.json"
            path.write_text(json.dumps(case), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "genai_trace.py"), str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
        self.assertEqual(proc.returncode, 1)
        result = json.loads(proc.stdout)[0]
        self.assertFalse(result["valid"])
        self.assertTrue(result["error"])
        self.assertIsNone(result["trace_context"])
        self.assertIsNone(result["root_span_id"])
        self.assertIsNone(result["totals"])
        self.assertEqual(result["spans"], [])
        self.assertEqual(result["agents"], [])


if __name__ == "__main__":
    unittest.main()

