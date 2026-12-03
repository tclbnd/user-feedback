"""Unit tests for rateledger.

The first two tests are the original smoke tests (no regression).  The
additional classes cover the strict RFC 3339 rewrite, the pure-integer
fixed-point token bucket, the half-open sliding window, atomic multi-rule
pre-check/rollback, exact Retry-After / RateLimit headers and the CLI
contract exercised by ``rate_check.py fixtures/strict_rateledger.json``.
"""
import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import rate_check
from rateledger import RateLedger, RateLimitError, evaluate_case, parse_rfc3339

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
T0_MS = 1735689600000  # 2025-01-01T00:00:00Z


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def iso_from_ms(ms):
    """Format an integer epoch-ms value as an RFC 3339 UTC string (test only)."""
    sec, millis = divmod(ms, 1000)
    base = datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{base}.{millis:03d}Z"


def make_ledger(rules, tenants=None):
    return RateLedger({"tier": {"rules": rules}}, tenants or {"u": "tier"})


class BasicRateLedgerTest(unittest.TestCase):
    def test_basic_parse_and_check(self):
        case = json.loads((ROOT / "fixtures/basic_ledger.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r = rep["results"]
        self.assertEqual(r[0]["epoch_ms"], 1735689600500)
        self.assertTrue(r[1]["allowed"])
        self.assertEqual(r[1]["status"], 200)

    def test_basic_reject_and_headers(self):
        case = json.loads((ROOT / "fixtures/basic_ledger.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r3 = rep["results"][3]
        self.assertFalse(r3["allowed"])
        self.assertEqual(r3["status"], 429)
        self.assertIn("Retry-After", r3["headers"])


class StrictRFC3339ParseTest(unittest.TestCase):
    def test_z_and_lowercase_z_and_t(self):
        for text in ("2025-01-01T00:00:00Z", "2025-01-01t00:00:00z"):
            d = parse_rfc3339(text)
            self.assertEqual(d["epoch_ms"], T0_MS)
            self.assertEqual(d["epoch_ns"], T0_MS * 1_000_000)
            self.assertEqual(d["offset_minutes"], 0)
            self.assertFalse(d["unknown_local_offset"])
            self.assertFalse(d["leap_second"])
            self.assertEqual(d["canonical_utc"], "2025-01-01T00:00:00Z")

    def test_zero_offset_semantics(self):
        plus_zero = parse_rfc3339("2025-01-01T08:00:00+00:00")
        self.assertEqual(plus_zero["offset_minutes"], 0)
        self.assertFalse(plus_zero["unknown_local_offset"])
        minus_zero = parse_rfc3339("2024-02-29t23:59:59.050000123-00:00")
        self.assertEqual(minus_zero["offset_minutes"], 0)
        self.assertTrue(minus_zero["unknown_local_offset"])
        self.assertEqual(minus_zero["epoch_ms"], 1709251199050)
        self.assertEqual(minus_zero["epoch_ns"], 1709251199050000123)
        self.assertEqual(minus_zero["canonical_utc"], "2024-02-29T23:59:59.050000123Z")

    def test_offset_conversion(self):
        d = parse_rfc3339("2025-06-01T08:00:00.500+08:00")
        self.assertEqual(d["offset_minutes"], 480)
        self.assertEqual(d["epoch_ms"], 1748736000500)
        self.assertEqual(d["canonical_utc"], "2025-06-01T00:00:00.5Z")
        west = parse_rfc3339("2025-01-01T00:00:00-05:00")
        self.assertEqual(west["epoch_ms"], 1735707600000)
        self.assertEqual(west["canonical_utc"], "2025-01-01T05:00:00Z")

    def test_fraction_digits_pure_integer_scaling(self):
        cases = {
            "2025-01-01T00:00:00.1Z": (1735689600100, 1735689600100000000,
                                       "2025-01-01T00:00:00.1Z"),
            "2025-01-01T00:00:00.01Z": (1735689600010, 1735689600010000000,
                                        "2025-01-01T00:00:00.01Z"),
            "2025-01-01T00:00:00.001Z": (1735689600001, 1735689600001000000,
                                         "2025-01-01T00:00:00.001Z"),
            "2025-01-01T00:00:00.500Z": (1735689600500, 1735689600500000000,
                                         "2025-01-01T00:00:00.5Z"),
            "2025-01-01T00:00:00.123456789Z": (1735689600123, 1735689600123456789,
                                                "2025-01-01T00:00:00.123456789Z"),
            "2025-01-01T00:00:00.999999999Z": (1735689600999, 1735689600999999999,
                                               "2025-01-01T00:00:00.999999999Z"),
        }
        for text, (ms, ns, canon) in cases.items():
            d = parse_rfc3339(text)
            self.assertEqual((d["epoch_ms"], d["epoch_ns"], d["canonical_utc"]),
                             (ms, ns, canon), text)
            self.assertIsInstance(d["epoch_ns"], int)

    def test_calendar_and_leap_year_validation(self):
        for text in ("2024-02-29T00:00:00Z", "2000-02-29T00:00:00Z",
                     "2024-04-30T00:00:00Z", "2023-12-31T23:59:59Z"):
            parse_rfc3339(text)  # must not raise
        for text in ("1900-02-29T00:00:00Z", "2025-02-29T00:00:00Z",
                     "2024-04-31T00:00:00Z", "2024-13-01T00:00:00Z",
                     "2024-00-01T00:00:00Z", "2024-01-00T00:00:00Z",
                     "2024-01-32T00:00:00Z"):
            with self.assertRaises(RateLimitError, msg=text):
                parse_rfc3339(text)

    def test_leap_second_merge(self):
        d = parse_rfc3339("2016-12-31T23:59:60Z")
        self.assertTrue(d["leap_second"])
        self.assertEqual(d["epoch_ms"], 1483228800000)
        self.assertEqual(d["epoch_ns"], 1483228800000000000)
        self.assertEqual(d["canonical_utc"], "2017-01-01T00:00:00Z")
        d2 = parse_rfc3339("2017-01-01T07:59:60+08:00")
        self.assertTrue(d2["leap_second"])
        self.assertEqual(d2["offset_minutes"], 480)
        self.assertEqual(d2["epoch_ms"], 1483228800000)
        self.assertEqual(d2["canonical_utc"], "2017-01-01T00:00:00Z")
        for bad in ("2016-12-31T23:58:60Z", "2016-12-31T22:59:60Z",
                    "2016-12-31T23:59:60+01:00", "2016-12-31T23:59:61Z"):
            with self.assertRaises(RateLimitError, msg=bad):
                parse_rfc3339(bad)

    def test_syntax_rejections(self):
        for text in ("2025-01-01 00:00:00Z",       # space separator
                     "2025-01-01T00:00:00",          # missing timezone
                     "2025-01-01T00:00:00.Z",        # empty fraction
                     "2025-01-01T00:00:00.1234567890Z",  # >9 digits
                     "2025-01-01T00:00:00+0800",     # offset missing colon
                     "2025-01-01T00:00:00+24:00",    # offset hour range
                     "2025-01-01T00:00:00-24:00",
                     "2025-01-01T00:00:00+08:60",    # offset minute range
                     "not-a-timestamp", ""):
            with self.assertRaises(RateLimitError, msg=repr(text)):
                parse_rfc3339(text)
        with self.assertRaises(RateLimitError):
            parse_rfc3339(None)


class IntegerTokenBucketTest(unittest.TestCase):
    def test_scaled_units_and_snapshot_fields(self):
        led = make_ledger([{"id": "tb_fine", "type": "token_bucket",
                            "capacity": 3, "refill_tokens": 1, "refill_ms": 300}])
        r = led.check("u", "2025-01-01T00:00:00.000Z", cost=1)
        self.assertTrue(r["allowed"])
        d = r["dimensions"][0]
        self.assertEqual(d["remaining"], 2)
        self.assertEqual(d["remaining_micro"], 2_000_000)
        self.assertEqual(d["reset_ms"], 300)
        self.assertEqual(d["reset_sec"], 1)
        self.assertEqual(r["headers"]["RateLimit"], '"tb_fine";r=2;t=1')
        self.assertEqual(r["headers"]["RateLimit-Policy"], '"tb_fine";q=3;w=1')
        # Committed state is exact integer scaled units.
        state = led.states[("u", "tb_fine")]
        self.assertEqual(state, {"units": 600, "last_ms": T0_MS})
        self.assertIsInstance(state["units"], int)

    def test_ceiling_wait_and_rollback_of_rejected_projection(self):
        led = make_ledger([{"id": "tb", "type": "token_bucket", "capacity": 1,
                            "refill_tokens": 1, "refill_ms": 300}])
        self.assertTrue(led.check("u", "2025-01-01T00:00:00.000Z", cost=1)["allowed"])
        # Only 1 of 300 scaled units has accrued at +1ms.
        r1 = led.check("u", "2025-01-01T00:00:00.001Z", cost=1)
        self.assertFalse(r1["allowed"])
        self.assertEqual(r1["retry_after_ms"], 299)
        self.assertEqual(r1["retry_after_sec"], 1)
        self.assertEqual(r1["headers"]["Retry-After"], "1")
        # The rejected projection is discarded: state still rests at t0/0 units.
        self.assertEqual(led.states[("u", "tb")], {"units": 0, "last_ms": T0_MS})
        r2 = led.check("u", "2025-01-01T00:00:00.299Z", cost=1)
        self.assertFalse(r2["allowed"])
        self.assertEqual(r2["retry_after_ms"], 1)  # ceiling of 1 missing unit
        r3 = led.check("u", "2025-01-01T00:00:00.300Z", cost=1)
        self.assertTrue(r3["allowed"])  # exactly one token refilled

    def test_cost_above_capacity_is_permanent(self):
        led = make_ledger([{"id": "tb", "type": "token_bucket", "capacity": 2,
                            "refill_tokens": 1, "refill_ms": 1000}])
        r = led.check("u", "2025-01-01T00:00:00Z", cost=3)
        self.assertFalse(r["allowed"])
        self.assertIsNone(r["retry_after_ms"])
        self.assertIsNone(r["retry_after_sec"])
        self.assertEqual(r["violated_rules"], ["tb"])
        self.assertNotIn("Retry-After", r["headers"])

    def test_zero_cost_check_is_accepted_and_consumes_nothing(self):
        led = make_ledger([
            {"id": "tb", "type": "token_bucket", "capacity": 2,
             "refill_tokens": 1, "refill_ms": 1000},
            {"id": "sw", "type": "sliding_window", "limit": 2, "window_ms": 1000},
        ])
        r = led.check("u", "2025-01-01T00:00:00Z", cost=0)
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(led.states[("u", "tb")]["units"], 2_000)
        # The zero-cost probe leaves full quota; a real cost-2 request still
        # fits both rules at the same timestamp.
        r2 = led.check("u", "2025-01-01T00:00:00Z", cost=2)
        self.assertTrue(r2["allowed"])

    def test_long_cycle_accumulation_has_no_float_drift(self):
        # Repeatedly drain to zero and refill exactly one token per 300ms;
        # a float accumulator would drift over thousands of cycles.
        rule = {"id": "tb_cycle", "type": "token_bucket", "capacity": 3,
                "refill_tokens": 1, "refill_ms": 300}
        led = make_ledger([rule])
        r = led.check("u", iso_from_ms(T0_MS), cost=3)
        self.assertTrue(r["allowed"])
        self.assertEqual(led.states[("u", "tb_cycle")]["units"], 0)
        for cycle in range(1, 2001):
            r = led.check("u", iso_from_ms(T0_MS + cycle * 300), cost=1)
            self.assertTrue(r["allowed"], f"cycle {cycle} should pass")
            self.assertEqual(led.states[("u", "tb_cycle")]["units"], 0,
                             f"drift at cycle {cycle}")
        snap = led.inspect("u", iso_from_ms(T0_MS + 2000 * 300))
        d = snap["dimensions"][0]
        self.assertEqual(d["remaining"], 0)
        # Empty bucket needs 3 tokens * 300ms to return to full capacity.
        self.assertEqual(d["reset_ms"], 900)
        self.assertEqual(d["reset_sec"], 1)
        # A read-only inspect one interval later projects exactly one token
        # of accrued refill without committing anything.
        snap2 = led.inspect("u", iso_from_ms(T0_MS + 2000 * 300 + 300))
        d2 = snap2["dimensions"][0]
        self.assertEqual(d2["remaining"], 1)
        self.assertEqual(d2["reset_ms"], 600)
        # The committed state is still exactly zero units.
        self.assertEqual(led.states[("u", "tb_cycle")]["units"], 0)


class SlidingWindowBoundaryTest(unittest.TestCase):
    def test_left_open_right_closed_boundary(self):
        led = make_ledger([{"id": "sw", "type": "sliding_window",
                           "limit": 1, "window_ms": 1000}])
        self.assertTrue(led.check("u", "2025-01-01T00:00:00.000Z", 1)["allowed"])
        before_boundary = led.check("u", "2025-01-01T00:00:00.999Z", 1)
        self.assertFalse(before_boundary["allowed"])
        self.assertEqual(before_boundary["retry_after_ms"], 1)
        self.assertEqual(before_boundary["retry_after_sec"], 1)
        # Entry exactly at now-window (t=0, now=1000) is evicted.
        at_boundary = led.check("u", "2025-01-01T00:00:01.000Z", 1)
        self.assertTrue(at_boundary["allowed"])
        self.assertEqual(led.states[("u", "sw")]["log"], [(T0_MS + 1000, 1)])

    def test_accumulation_wait_uses_earliest_releasing_entry(self):
        led = make_ledger([{"id": "sw", "type": "sliding_window",
                             "limit": 2, "window_ms": 1000}])
        led.check("u", "2025-01-01T00:00:00.000Z", 1)
        led.check("u", "2025-01-01T00:00:00.100Z", 1)
        r = led.check("u", "2025-01-01T00:00:00.500Z", 1)
        self.assertFalse(r["allowed"])
        self.assertEqual(r["retry_after_ms"], 500)
        self.assertEqual(r["retry_after_sec"], 1)
        self.assertEqual(r["headers"]["Retry-After"], "1")
        self.assertEqual(r["dimensions"][0]["reset_ms"], 500)

    def test_bulk_entry_release(self):
        led = make_ledger([{"id": "sw", "type": "sliding_window",
                             "limit": 3, "window_ms": 1000}])
        led.check("u", "2025-01-01T00:00:00.000Z", 2)
        led.check("u", "2025-01-01T00:00:00.100Z", 1)
        r = led.check("u", "2025-01-01T00:00:00.200Z", 2)
        self.assertFalse(r["allowed"])
        # Need 2 freed; the oldest entry (cost 2 at t=0) releases at t=1000.
        self.assertEqual(r["retry_after_ms"], 800)
        self.assertEqual(r["retry_after_sec"], 1)

    def test_cost_over_limit_permanent(self):
        led = make_ledger([{"id": "sw", "type": "sliding_window",
                             "limit": 2, "window_ms": 1000}])
        r = led.check("u", "2025-01-01T00:00:00Z", cost=3)
        self.assertFalse(r["allowed"])
        self.assertIsNone(r["retry_after_ms"])
        self.assertNotIn("Retry-After", r["headers"])

    def test_idle_inspect_reports_zero_reset(self):
        led = make_ledger([
            {"id": "sw", "type": "sliding_window", "limit": 2, "window_ms": 1000},
            {"id": "tb", "type": "token_bucket", "capacity": 2,
             "refill_tokens": 1, "refill_ms": 1000},
        ])
        snap = led.inspect("u", "2025-01-01T00:00:00Z")
        by_id = {d["rule_id"]: d for d in snap["dimensions"]}
        self.assertNotIn("allowed", by_id["sw"])
        self.assertEqual((by_id["sw"]["remaining"], by_id["sw"]["reset_sec"]), (2, 0))
        self.assertEqual((by_id["tb"]["remaining"], by_id["tb"]["reset_sec"]), (2, 0))
        self.assertIn('"sw";r=2;t=0', snap["headers"]["RateLimit"])
        self.assertNotIn("Retry-After", snap["headers"])


class AtomicMultiRuleTest(unittest.TestCase):
    def _tiers(self):
        return {"tier": {"rules": [
            {"id": "tb_loose", "type": "token_bucket", "capacity": 10,
             "refill_tokens": 1, "refill_ms": 1000},
            {"id": "sw_pay", "type": "sliding_window", "limit": 1,
             "window_ms": 2500, "endpoints": ["/pay"]},
        ]}}

    def test_later_failure_rolls_back_earlier_deductions(self):
        led = RateLedger(self._tiers(), {"u": "tier"})
        ok1 = led.check("u", "2025-01-01T00:00:00Z", cost=1, endpoint="/pay")
        self.assertTrue(ok1["allowed"])
        self.assertEqual(led.states[("u", "tb_loose")]["units"], 9_000)
        self.assertEqual(led.states[("u", "sw_pay")]["log"], [(T0_MS, 1)])

        ok2 = led.check("u", "2025-01-01T00:00:00.100Z", cost=1, endpoint="/pay")
        self.assertFalse(ok2["allowed"])
        self.assertEqual(ok2["violated_rules"], ["sw_pay"])
        verdicts = {d["rule_id"]: d["allowed"] for d in ok2["dimensions"]}
        self.assertTrue(verdicts["tb_loose"])   # pre-check passed
        self.assertFalse(verdicts["sw_pay"])    # but the request fails atomically
        # Full rollback: the passing TB kept its pre-request quota ...
        self.assertEqual(led.states[("u", "tb_loose")]["units"], 9_000)
        # ... and the failing window kept its single committed entry.
        self.assertEqual(led.states[("u", "sw_pay")]["log"], [(T0_MS, 1)])

        # A /read request matches only the TB; refill spans the gap exactly.
        rd = led.check("u", "2025-01-01T00:00:00.200Z", cost=1, endpoint="/read")
        self.assertTrue(rd["allowed"])
        self.assertEqual(rd["dimensions"][0]["rule_id"], "tb_loose")
        self.assertEqual(rd["dimensions"][0]["remaining"], 8)

    def test_retry_after_is_max_ceiling_of_all_violations(self):
        tiers = {"tier": {"rules": [
            {"id": "tb", "type": "token_bucket", "capacity": 1,
             "refill_tokens": 1, "refill_ms": 1000},
            {"id": "sw", "type": "sliding_window", "limit": 1, "window_ms": 3000},
        ]}}
        led = RateLedger(tiers, {"u": "tier"})
        self.assertTrue(led.check("u", "2025-01-01T00:00:00Z", 1)["allowed"])
        r = led.check("u", "2025-01-01T00:00:00.500Z", 1)
        self.assertFalse(r["allowed"])
        self.assertEqual(r["violated_rules"], ["tb", "sw"])
        self.assertEqual(r["retry_after_ms"], 2500)  # max(500 tb, 2500 sw)
        self.assertEqual(r["retry_after_sec"], 3)    # ceil(2500/1000)
        self.assertEqual(r["headers"]["Retry-After"], "3")
        self.assertEqual(
            r["headers"]["RateLimit"],
            '"tb";r=0;t=1, "sw";r=0;t=3',
        )
        self.assertEqual(
            r["headers"]["RateLimit-Policy"],
            '"tb";q=1;w=1, "sw";q=1;w=3',
        )

    def test_mix_of_finite_and_permanent_violation_nulls_headers(self):
        tiers = {"tier": {"rules": [
            {"id": "tb", "type": "token_bucket", "capacity": 10,
             "refill_tokens": 1, "refill_ms": 1000},
            {"id": "sw", "type": "sliding_window", "limit": 1,
             "window_ms": 2500, "endpoints": ["/pay"]},
        ]}}
        led = RateLedger(tiers, {"u": "tier"})
        # Drain the TB via an endpoint that does not match the window rule.
        self.assertTrue(led.check("u", "2025-01-01T00:00:00Z", cost=10,
                                 endpoint="/read")["allowed"])
        r = led.check("u", "2025-01-01T00:00:00Z", cost=2, endpoint="/pay")
        self.assertFalse(r["allowed"])
        self.assertEqual(set(r["violated_rules"]), {"tb", "sw"})
        self.assertIsNone(r["retry_after_ms"])
        self.assertIsNone(r["retry_after_sec"])
        self.assertNotIn("Retry-After", r["headers"])
        # Rollback leaves the drained TB at zero (the cost-2 plan never commits).
        self.assertEqual(led.states[("u", "tb")]["units"], 0)

    def test_inspect_is_read_only_and_does_not_advance_clock(self):
        led = make_ledger([
            {"id": "tb", "type": "token_bucket", "capacity": 2,
             "refill_tokens": 1, "refill_ms": 1000},
            {"id": "sw", "type": "sliding_window", "limit": 2, "window_ms": 1000},
        ])
        led.check("u", "2025-01-01T00:00:00.000Z", 1)
        snap = led.inspect("u", "2025-01-01T00:00:00.200Z")
        self.assertNotIn("allowed", snap["dimensions"][0])
        self.assertEqual(led.states[("u", "tb")]["units"], 1_000)
        self.assertEqual(led.states[("u", "sw")]["log"], [(T0_MS, 1)])
        # The inspect at .200 must not move the tenant clock: a check at .150
        # is still not a regression against the last real check at .000.
        later = led.check("u", "2025-01-01T00:00:00.150Z", 1)
        self.assertTrue(later["allowed"])

    def test_tenant_clock_regression_and_tenant_isolation(self):
        led = make_ledger([{"id": "tb", "type": "token_bucket", "capacity": 2,
                             "refill_tokens": 1, "refill_ms": 1000}],
                          tenants={"a": "tier", "b": "tier"})
        led.check("a", "2025-01-01T00:00:01Z")
        with self.assertRaises(RateLimitError):
            led.check("a", "2025-01-01T00:00:00Z")
        with self.assertRaises(RateLimitError):
            led.inspect("a", "2025-01-01T00:00:00.500Z")
        # Independent tenant clock and bucket.
        self.assertTrue(led.check("b", "2025-01-01T00:00:00Z")["allowed"])


class StrictFixtureGoldenTest(unittest.TestCase):
    def test_strict_fixture_report(self):
        rep = evaluate_case(load_fixture("strict_rateledger.json"))
        self.assertTrue(rep["valid"], rep.get("error"))
        rs = rep["results"]
        self.assertEqual(len(rs), 12)

        # Two strict parse operations.
        self.assertEqual(rs[0]["epoch_ns"], 1709251199050000123)
        self.assertTrue(rs[0]["unknown_local_offset"])
        self.assertEqual(rs[0]["canonical_utc"], "2024-02-29T23:59:59.050000123Z")
        self.assertTrue(rs[1]["leap_second"])
        self.assertEqual(rs[1]["epoch_ms"], 1483228800000)

        # /pay @0: all three rules pass.
        self.assertTrue(rs[2]["allowed"])
        self.assertEqual([d["rule_id"] for d in rs[2]["dimensions"]],
                         ["tb_fine", "sw_sec", "ep_pay"])

        # /pay @100: ep_pay (1 / 2500ms) rejects; atomic rollback of the
        # individually-passing tb_fine and sw_sec plans.
        self.assertFalse(rs[3]["allowed"])
        self.assertEqual(rs[3]["violated_rules"], ["ep_pay"])
        self.assertEqual(rs[3]["retry_after_ms"], 2400)
        self.assertEqual(rs[3]["retry_after_sec"], 3)
        self.assertEqual(rs[3]["headers"]["Retry-After"], "3")

        # Inspect @200 is a snapshot of the committed state after op @0:
        # tb_fine still has 2 tokens (the @100 deduction was rolled back).
        insp = rs[4]
        self.assertEqual(insp["op"], "inspect")
        self.assertNotIn("allowed", insp["dimensions"][0])
        by_id = {d["rule_id"]: d for d in insp["dimensions"]}
        self.assertEqual(by_id["tb_fine"]["remaining"], 2)
        self.assertEqual(by_id["ep_pay"]["reset_ms"], 2300)

        # /read @300 passes (tb refilled exactly to cap, sw has room for 2).
        self.assertTrue(rs[5]["allowed"])
        # /read @500: sw_sec rejects with exact 500ms wait.
        self.assertFalse(rs[6]["allowed"])
        self.assertEqual(rs[6]["violated_rules"], ["sw_sec"])
        self.assertEqual(rs[6]["retry_after_ms"], 500)
        self.assertEqual(rs[6]["retry_after_sec"], 1)
        # /read @1000: t=0 entry leaves the left-open window exactly.
        self.assertTrue(rs[7]["allowed"])

        # Same timestamp cost=3: tb finite wait AND sw cost>limit permanent
        # -> the strictest outcome nullifies Retry-After entirely.
        r8 = rs[8]
        self.assertFalse(r8["allowed"])
        self.assertEqual(r8["violated_rules"], ["tb_fine", "sw_sec"])
        self.assertIsNone(r8["retry_after_ms"])
        self.assertIsNone(r8["retry_after_sec"])
        self.assertNotIn("Retry-After", r8["headers"])
        self.assertIn("RateLimit", r8["headers"])
        self.assertIn("RateLimit-Policy", r8["headers"])

        # t_free independent tenant: cost 2 drains the bucket exactly, then
        # cost 1 waits 1000ms, then cost 3 exceeds capacity -> permanent.
        self.assertTrue(rs[9]["allowed"])
        self.assertEqual(rs[9]["dimensions"][0]["remaining"], 0)
        self.assertFalse(rs[10]["allowed"])
        self.assertEqual(rs[10]["retry_after_ms"], 1000)
        self.assertEqual(rs[10]["headers"]["Retry-After"], "1")
        self.assertFalse(rs[11]["allowed"])
        self.assertIsNone(rs[11]["retry_after_ms"])
        self.assertNotIn("Retry-After", rs[11]["headers"])

        for r in rs:
            if r["op"] == "check":
                self.assertEqual(r["status"], 200 if r["allowed"] else 429)
                self.assertIn("RateLimit", r["headers"])
                self.assertIn("RateLimit-Policy", r["headers"])
                self.assertEqual(
                    sorted(r["headers"].keys()),
                    [k for k in ("RateLimit", "RateLimit-Policy", "Retry-After")
                     if k in r["headers"]],
                )

    def test_cli_runs_strict_fixture_and_exits_zero(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = rate_check.main([str(FIXTURES / "strict_rateledger.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["name"], "strict_rateledger")
        self.assertEqual(len(reports[0]["results"]), 12)

    def test_cli_no_arguments_exits_two(self):
        with redirect_stdout(io.StringIO()):
            rc = rate_check.main([])
        self.assertEqual(rc, 2)


class SchemaAndErrorContractTest(unittest.TestCase):
    def _report(self, case):
        return evaluate_case(case, default_name="case")

    def test_duplicate_rule_ids_rejected(self):
        case = {"tiers": {"t": {"rules": [
            {"id": "r", "type": "token_bucket", "capacity": 1,
             "refill_tokens": 1, "refill_ms": 100},
            {"id": "r", "type": "sliding_window", "limit": 1, "window_ms": 100},
        ]}}, "tenants": {"u": "t"}, "operations": []}
        rep = self._report(case)
        self.assertFalse(rep["valid"])
        self.assertIn("duplicate rule id", rep["error"])
        self.assertEqual(rep["results"], [])

    def test_boolean_is_not_a_valid_integer(self):
        case = {"tiers": {"t": {"rules": [
            {"id": "r", "type": "token_bucket", "capacity": True,
             "refill_tokens": 1, "refill_ms": 100}]}},
            "tenants": {"u": "t"},
            "operations": [{"op": "check", "tenant": "u",
                            "timestamp": "2025-01-01T00:00:00Z"}]}
        rep = self._report(case)
        self.assertFalse(rep["valid"])

    def test_illegal_rule_id_characters(self):
        for bad_id in ("a b", 'a"b', "a;b", "a,b", "a\nb", ""):
            case = {"tiers": {"t": {"rules": [
                {"id": bad_id, "type": "token_bucket", "capacity": 1,
                 "refill_tokens": 1, "refill_ms": 100}]}},
                "tenants": {"u": "t"}, "operations": []}
            rep = self._report(case)
            self.assertFalse(rep["valid"], f"id={bad_id!r} should be rejected")

    def test_unknown_tenant_and_unknown_tier(self):
        rep = self._report({"tiers": {}, "tenants": {},
                            "operations": [{"op": "check", "tenant": "nope",
                                             "timestamp": "2025-01-01T00:00:00Z"}]})
        self.assertFalse(rep["valid"])
        self.assertIn("unknown tenant", rep["error"])
        rep2 = self._report({"tiers": {"t": {"rules": []}},
                             "tenants": {"u": "missing"}, "operations": []})
        self.assertFalse(rep2["valid"])
        self.assertIn("unknown tier", rep2["error"])

    def test_invalid_timestamp_operation_marks_case_invalid(self):
        case = load_fixture("basic_ledger.json")
        case["operations"] = [{"op": "parse_time",
                               "timestamp": "2025-02-29T00:00:00Z"}]
        rep = evaluate_case(case)
        self.assertFalse(rep["valid"])
        self.assertIn("invalid", rep["error"])

    def test_per_tenant_timestamp_regression_marks_case_invalid(self):
        case = {"tiers": {"t": {"rules": [
            {"id": "r", "type": "token_bucket", "capacity": 2,
             "refill_tokens": 1, "refill_ms": 1000}]}},
            "tenants": {"u": "t"},
            "operations": [
                {"op": "check", "tenant": "u", "timestamp": "2025-01-01T00:00:01Z"},
                {"op": "check", "tenant": "u", "timestamp": "2025-01-01T00:00:00Z"},
            ]}
        rep = evaluate_case(case)
        self.assertFalse(rep["valid"])
        self.assertIn("regression", rep["error"])

    def test_unsupported_operation(self):
        rep = self._report({"tiers": {}, "tenants": {},
                            "operations": [{"op": "frobnicate"}]})
        self.assertFalse(rep["valid"])
        self.assertIn("unsupported op", rep["error"])


if __name__ == "__main__":
    unittest.main()

