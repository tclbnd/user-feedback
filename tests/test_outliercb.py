import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from outliercb import OutlierError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))["result"]


def run(payload):
    return evaluate_case(payload)["result"]


def case(config=None, hosts=("a", "b", "c"), events=None):
    return {"name": "t", "config": config or {}, "hosts": list(hosts), "events": events or []}


def resp(host, status, t, count=1):
    return {"t": t, "type": "response", "host": host, "status": status, "count": count}


def local(host, result, t, count=1):
    return {"t": t, "type": "local", "host": host, "result": result, "count": count}


class BasicOutlierTest(unittest.TestCase):
    def test_consecutive_5xx_ejection_and_recovery(self):
        res = load("basic_outliercb.json")
        self.assertEqual([(e["host"], e["reason"], e["duration_ms"]) for e in res["ejections"]],
                         [("10.0.0.1:8080", "consecutive_5xx", 10000)])
        self.assertEqual(res["unejections"], [{"t": 10100, "host": "10.0.0.1:8080"}])

    def test_retry_budget_minimum_concurrency(self):
        res = load("basic_outliercb.json")
        self.assertEqual([r["allowed"] for r in res["retries"]], [True, True, True, False, True])
        self.assertEqual({r["limit"] for r in res["retries"]}, {3})

    def test_unknown_host_rejected(self):
        with self.assertRaises(OutlierError):
            evaluate_case({"name": "x", "hosts": ["a"], "events": [{"t": 0, "type": "response", "host": "b", "status": 200}]})


class LocalOriginTest(unittest.TestCase):
    def test_split_false_local_failure_also_drives_5xx(self):
        res = run(case({"consecutive_5xx": 3, "consecutive_local_origin_failure": 5},
                       events=[local("a", "timeout", 0, count=3)]))
        self.assertEqual([(e["host"], e["reason"]) for e in res["ejections"]], [("a", "consecutive_5xx")])
        host_a = next(h for h in res["hosts"] if h["host"] == "a")
        self.assertTrue(host_a["ejected"])
        # The 5xx counter is reset by its own ejection; the local counter is not.
        self.assertEqual((host_a["consecutive_5xx"], host_a["consecutive_local_origin_failure"]), (0, 3))

    def test_split_true_local_and_external_counters_are_independent(self):
        res = run(case({"split_external_local_origin_errors": True,
                        "consecutive_5xx": 3, "consecutive_local_origin_failure": 5},
                       events=[local("a", "timeout", 0, count=3),
                               local("a", "connect_failed", 1, count=2)]))
        self.assertEqual([e["reason"] for e in res["ejections"]], ["consecutive_local_origin_failure"])
        host_a = next(h for h in res["hosts"] if h["host"] == "a")
        self.assertEqual((host_a["consecutive_5xx"], host_a["consecutive_local_origin_failure"]), (0, 0))

    def test_local_success_reset_scope_follows_split_flag(self):
        events = [resp("a", 503, 0), resp("a", 503, 1), local("a", "success", 2)]
        split = run(case({"split_external_local_origin_errors": True}, events=events))
        kept = next(h for h in split["hosts"] if h["host"] == "a")
        self.assertEqual(kept["consecutive_5xx"], 2)  # local success leaves external counter alone
        merged = run(case({"split_external_local_origin_errors": False}, events=events))
        cleared = next(h for h in merged["hosts"] if h["host"] == "a")
        self.assertEqual(cleared["consecutive_5xx"], 0)

    def test_ejected_host_ignores_further_events_until_recovery(self):
        res = run(case({"consecutive_5xx": 3},
                       events=[resp("a", 503, 0), resp("a", 503, 1), resp("a", 503, 2),
                               resp("a", 503, 3), local("a", "reset", 4),
                               {"t": 30002, "type": "interval"}]))
        self.assertEqual(len(res["ejections"]), 1)
        host_a = next(h for h in res["hosts"] if h["host"] == "a")
        self.assertFalse(host_a["ejected"])
        self.assertEqual(res["unejections"], [{"t": 30002, "host": "a"}])


class EjectionGateTest(unittest.TestCase):
    def test_max_ejection_percent_denial(self):
        res = run(case({"max_ejection_percent": 10, "consecutive_5xx": 3},
                       events=[resp("a", 503, 0), resp("a", 503, 1), resp("a", 503, 2),
                               resp("b", 503, 3), resp("b", 503, 4), resp("b", 503, 5)]))
        self.assertEqual([e["host"] for e in res["ejections"]], ["a"])
        self.assertEqual(res["denied"], [{"t": 5, "host": "b", "reason": "consecutive_5xx",
                                          "cause": "MAX_EJECTION_PERCENT"}])
        host_b = next(h for h in res["hosts"] if h["host"] == "b")
        self.assertFalse(host_b["ejected"])
        self.assertEqual(host_b["consecutive_5xx"], 3)  # counters survive a denial

    def test_last_healthy_host_denial(self):
        res = run(case({"max_ejection_percent": 100, "consecutive_5xx": 3}, hosts=("a",),
                       events=[resp("a", 503, 0), resp("a", 503, 1), resp("a", 503, 2)]))
        self.assertEqual(res["ejections"], [])
        self.assertEqual(res["denied"], [{"t": 2, "host": "a", "reason": "consecutive_5xx",
                                          "cause": "LAST_HEALTHY_HOST"}])

    def test_ejection_duration_backoff_and_cap(self):
        # Each burst ejects; the following interval releases the host exactly
        # at its (backed-off) ejection deadline, so the next burst is live.
        events = [
            resp("a", 503, 0), resp("a", 503, 1), resp("a", 503, 2),
            {"t": 10002, "type": "interval"},
            resp("a", 503, 10003), resp("a", 503, 10004), resp("a", 503, 10005),
            {"t": 40002, "type": "interval"},
            resp("a", 503, 40003), resp("a", 503, 40004), resp("a", 503, 40005),
        ]
        res = run(case({"base_ejection_time_ms": 10000, "max_ejection_time_ms": 25000,
                        "consecutive_5xx": 3}, events=events))
        self.assertEqual([(e["ejection_count"], e["duration_ms"]) for e in res["ejections"]],
                         [(1, 10000), (2, 20000), (3, 25000)])
        self.assertEqual([u["t"] for u in res["unejections"]], [10002, 40002])


class SuccessRateTest(unittest.TestCase):
    def _volume_events(self):
        events = []
        for _ in range(10):
            events.append(resp("a", 200, 0))
            events.append(resp("b", 200, 0))
        for _ in range(9):
            events.append(resp("c", 200, 0))
        events.append(resp("c", 503, 0))
        for _ in range(10):
            events.append(resp("d", 503, 0))
        for _ in range(9):  # below request volume, must not qualify
            events.append(resp("e", 503, 1))
        events.append({"t": 100, "type": "interval"})
        return events

    def test_success_rate_round_stats_and_ejection(self):
        res = run(case({"success_rate_minimum_hosts": 4, "success_rate_request_volume": 10,
                        "success_rate_stdev_factor": 1000, "consecutive_5xx": 100},
                       hosts=("a", "b", "c", "d", "e"), events=self._volume_events()))
        round_entry = res["success_rate_rounds"][0]
        # Qualified: a/b (SR 100, 10 req), c (SR 90, 10 req), d (SR 0, 10 req).
        # e only has 9 requests and is excluded by the volume gate.
        self.assertEqual(round_entry["qualified_hosts"], 4)
        self.assertEqual(round_entry["mean"], 72.5)
        self.assertEqual(round_entry["stdev"], 42.0565)
        self.assertEqual(round_entry["threshold"], 30.4435)
        self.assertEqual([(e["host"], e["reason"]) for e in res["ejections"]], [("d", "success_rate")])
        host_d = next(h for h in res["hosts"] if h["host"] == "d")
        self.assertTrue(host_d["ejected"])
        # success-rate ejections do not touch consecutive counters
        self.assertEqual(host_d["consecutive_5xx"], 10)

    def test_round_without_enough_hosts_emits_null_stats(self):
        res = run(case({"success_rate_minimum_hosts": 5, "success_rate_request_volume": 10,
                        "consecutive_5xx": 100},
                       hosts=("a", "b", "c", "d", "e"), events=self._volume_events()))
        round_entry = res["success_rate_rounds"][0]
        self.assertEqual(round_entry["qualified_hosts"], 4)
        self.assertIsNone(round_entry["mean"])
        self.assertIsNone(round_entry["threshold"])
        self.assertEqual(res["ejections"], [])

    def test_interval_counters_reset_between_rounds(self):
        events = [resp("a", 503, 0), {"t": 100, "type": "interval"},
                  {"t": 200, "type": "interval"}]
        res = run(case({"success_rate_request_volume": 1}, events=events))
        self.assertEqual([r["qualified_hosts"] for r in res["success_rate_rounds"]], [1, 0])


class RetryBudgetTest(unittest.TestCase):
    def test_pending_requests_count_toward_budget_with_ceiling(self):
        res = run(case({"retry_budget_percent": 25, "min_retry_concurrency": 2},
                       events=[{"t": 0, "type": "retry", "active_requests": 6, "pending_requests": 6}]))
        self.assertEqual(res["retries"][0]["limit"], 3)  # ceil(12 * 0.25), not floor

    def test_ceiling_when_budget_floor_is_zero(self):
        res = run(case({"retry_budget_percent": 20, "min_retry_concurrency": 0},
                       events=[{"t": 0, "type": "retry", "active_requests": 1}]))
        self.assertEqual(res["retries"][0]["limit"], 1)  # ceil(0.2)

    def test_retry_lifecycle_allows_again_after_done(self):
        events = [{"t": t, "type": "retry", "active_requests": 5} for t in range(2)]
        events += [{"t": 2, "type": "retry_done"}, {"t": 3, "type": "retry", "active_requests": 5}]
        res = run(case({"retry_budget_percent": 20, "min_retry_concurrency": 1}, events=events))
        self.assertEqual([r["allowed"] for r in res["retries"]], [True, False, True])
        self.assertEqual(res["retries"][-1]["active_retries"], 1)


class ValidationTest(unittest.TestCase):
    def assert_invalid(self, payload):
        with self.assertRaises(OutlierError):
            evaluate_case(payload)

    def test_schema_violations(self):
        base = case(events=[])
        self.assert_invalid({**base, "name": ""})
        self.assert_invalid({**base, "hosts": ["a", "a"]})
        self.assert_invalid(case(events=[{"t": -1, "type": "interval"}]))
        self.assert_invalid(case(events=[{"t": 5, "type": "interval"}, {"t": 4, "type": "interval"}]))
        self.assert_invalid(case(events=[resp("a", 99, 0)]))
        self.assert_invalid(case(events=[resp("a", 600, 0)]))
        self.assert_invalid(case(events=[resp("a", 500, 0, count=0)]))
        self.assert_invalid(case(events=[local("a", "nope", 0)]))
        self.assert_invalid(case(events=[{"t": 0, "type": "retry", "active_requests": -1}]))
        self.assert_invalid(case(events=[{"t": 0, "type": "retry", "active_requests": 1, "pending_requests": -1}]))
        self.assert_invalid(case(events=[{"t": 0, "type": "mystery"}]))

    def test_config_violations(self):
        self.assert_invalid(case({"retry_budget_percent": 120.0}))
        self.assert_invalid(case({"base_ejection_time_ms": -1}))
        self.assert_invalid(case({"max_ejection_percent": 101}))
        self.assert_invalid(case({"consecutive_5xx": True}))
        self.assert_invalid(case({"split_external_local_origin_errors": "yes"}))
        self.assert_invalid({"name": "t", "hosts": ["a"], "config": [], "events": []})


class CliTest(unittest.TestCase):
    def _module(self):
        spec = importlib.util.spec_from_file_location(
            "outliercb_check", FIXTURES.parent / "outliercb_check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_exit_codes(self):
        module = self._module()
        self.assertEqual(module.main([]), 2)
        with tempfile.TemporaryDirectory(dir=FIXTURES.parent) as tmp:
            good = Path(tmp) / "good.json"
            bad = Path(tmp) / "bad.json"
            good.write_text(json.dumps(case()), encoding="utf-8")
            bad.write_text("{not json", encoding="utf-8")
            self.assertEqual(module.main([str(good)]), 0)
            self.assertEqual(module.main([str(bad)]), 1)
            self.assertEqual(module.main([str(good), str(bad)]), 1)
