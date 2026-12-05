import json
import os
import tempfile
import unittest
from pathlib import Path

from grpcretry import RetryConfigError, evaluate_case, parse_duration, parse_pushback, parse_status

RETRY = {
    "maxAttempts": 3,
    "initialBackoff": "0.1s",
    "maxBackoff": "0.2s",
    "backoffMultiplier": 2,
    "retryableStatusCodes": ["UNAVAILABLE"],
}
HEDGING = {"maxAttempts": 3, "hedgingDelay": "0.1s", "nonFatalStatusCodes": ["UNAVAILABLE"]}
RPC = {"id": "r", "start": 0, "attempts": [{"status": "OK", "latency": 1}]}


def case(config):
    return {"name": "t", "config": config, "rpcs": [RPC]}


class ParserTest(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(parse_duration("0.2s"), 200)
        self.assertEqual(parse_duration("1s"), 1000)
        self.assertEqual(parse_duration("0.001s"), 1)
        for bad in ("0.2", "200ms", ".2s", "0.1234s", 200, None):
            with self.assertRaises(RetryConfigError):
                parse_duration(bad)

    def test_parse_status(self):
        self.assertEqual(parse_status("unavailable"), "UNAVAILABLE")
        self.assertEqual(parse_status(14), "UNAVAILABLE")
        self.assertEqual(parse_status(0), "OK")
        for bad in ("TIMEOUT", 17, -1, True):
            with self.assertRaises(RetryConfigError):
                parse_status(bad)

    def test_parse_pushback(self):
        self.assertEqual(parse_pushback("400"), 400)
        self.assertEqual(parse_pushback("-1"), -1)
        self.assertIsNone(parse_pushback(None))
        self.assertIsNone(parse_pushback("soon"))
        self.assertIsNone(parse_pushback(""))


class SchemaValidationTest(unittest.TestCase):
    def assert_invalid(self, payload):
        with self.assertRaises(RetryConfigError):
            evaluate_case(payload)

    def test_top_level_fields(self):
        self.assert_invalid({})
        self.assert_invalid({"name": "t", "rpcs": []})
        self.assert_invalid({"name": "", "config": {}, "rpcs": [RPC]})
        self.assert_invalid({"name": "t", "config": [], "rpcs": [RPC]})
        # config may be omitted entirely; the rpc then runs without a policy.
        rep = evaluate_case({"name": "t", "rpcs": [RPC]})
        self.assertEqual(rep["rpcs"][0]["policy"], "none")

    def test_cannot_set_both_policies(self):
        self.assert_invalid(case({"retryPolicy": RETRY, "hedgingPolicy": HEDGING}))

    def test_retry_policy_fields(self):
        for patch in (
                {"maxAttempts": 1}, {"maxAttempts": 2.0}, {"maxAttempts": True},
                {"initialBackoff": "0s"}, {"maxBackoff": "bad"},
                {"backoffMultiplier": 0}, {"backoffMultiplier": -1.5},
                {"retryableStatusCodes": []}, {"retryableStatusCodes": "NOPE"}):
            broken = {**RETRY, **patch}
            self.assert_invalid(case({"retryPolicy": broken}))

    def test_hedging_policy_fields(self):
        for patch in ({"maxAttempts": 1}, {"maxAttempts": 0}, {"hedgingDelay": "soon"},
                      {"nonFatalStatusCodes": "UNAVAILABLE"}):
            broken = {**HEDGING, **patch}
            self.assert_invalid(case({"hedgingPolicy": broken}))

    def test_hedging_defaults(self):
        # with the default empty nonFatalStatusCodes every non-OK status is
        # fatal; supply two scripts because the second hedge timer is armed
        # before the first (instant) response commits the rpc.
        payload = case({"hedgingPolicy": {"maxAttempts": 2, "hedgingDelay": "1s"}})
        payload["rpcs"] = [{"id": "r", "start": 0,
                            "attempts": [{"status": "UNAVAILABLE", "latency": 1},
                                         {"status": "OK", "latency": 1}]}]
        rep = evaluate_case(payload)
        self.assertEqual(rep["rpcs"][0]["policy"], "hedging")
        self.assertEqual(rep["rpcs"][0]["reason"], "FATAL_STATUS")
        self.assertEqual(len(rep["rpcs"][0]["attempts"]), 1)

    def test_throttling_fields(self):
        for patch in ({"maxTokens": 0}, {"maxTokens": 1001}, {"maxTokens": 1.5},
                      {"tokenRatio": 0}, {"tokenRatio": -1}):
            broken = {**{"maxTokens": 10, "tokenRatio": 0.25}, **patch}
            self.assert_invalid(case({"retryThrottling": broken}))

    def test_jitter_factor_range(self):
        self.assert_invalid(case({"retryPolicy": RETRY, "jitterFactor": 0}))
        self.assert_invalid(case({"retryPolicy": RETRY, "jitterFactor": 1.1}))
        evaluate_case(case({"retryPolicy": RETRY, "jitterFactor": 1}))
        evaluate_case(case({"retryPolicy": RETRY, "jitterFactor": 0.001}))

    def test_rpc_fields(self):
        base = {"name": "t", "config": {"retryPolicy": RETRY}, "rpcs": []}
        self.assert_invalid({**base, "rpcs": [{"id": "", "start": 0,
                                               "attempts": [{"status": "OK", "latency": 1}]}]})
        self.assert_invalid({**base, "rpcs": [{"id": "r", "start": -1,
                                               "attempts": [{"status": "OK", "latency": 1}]}]})
        self.assert_invalid({**base, "rpcs": [{"id": "r", "start": 0, "attempts": []}]})
        self.assert_invalid({**base, "rpcs": [{"id": "r", "start": 0,
                                               "attempts": [{"status": "OK", "latency": -1}]}]})
        self.assert_invalid({**base, "rpcs": [{"id": "r", "start": 0,
                                               "attempts": [{"status": "BOGUS", "latency": 1}]}]})
        self.assert_invalid({**base, "rpcs": [
            {"id": "r", "start": 0, "attempts": [{"status": "OK", "latency": 1}]},
            {"id": "r", "start": 0, "attempts": [{"status": "OK", "latency": 1}]}]})


class CliErrorTest(unittest.TestCase):
    def test_invalid_file_reports_valid_false(self):
        import grpcretry_check

        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps({"name": "x", "rpcs": []}), encoding="utf-8")
            code = grpcretry_check.main([str(path)])
            self.assertEqual(code, 1)

    def test_missing_file_exit_code(self):
        import grpcretry_check

        self.assertEqual(grpcretry_check.main(["/no/such/file.json"]), 1)
        self.assertEqual(grpcretry_check.main([]), 2)


if __name__ == "__main__":
    unittest.main()