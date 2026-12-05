import unittest

from grpcretry import RetryConfigError, evaluate_case

RETRY = {
    "maxAttempts": 5,
    "initialBackoff": "0.1s",
    "maxBackoff": "0.3s",
    "backoffMultiplier": 2,
    "retryableStatusCodes": ["UNAVAILABLE"],
}


def case(rpcs, config=None):
    return {"name": "t", "config": config if config is not None else {"retryPolicy": RETRY},
            "rpcs": rpcs}


def rpc(rpc_id, *attempts, start=0):
    return {"id": rpc_id, "start": start,
            "attempts": [{"status": s, "latency": lat} for s, lat in attempts]}


class RetryScheduleTest(unittest.TestCase):
    def test_exponential_backoff_grows_with_failure_count(self):
        # backoff sequence: 100 -> 200 -> 300 (capped) -> 300; each attempt
        # takes 10ms, so retry starts are 110, 320, 630, 940.
        rep = evaluate_case(case([rpc("r", *[("UNAVAILABLE", 10)] * 5),
                                  rpc("ok", ("UNAVAILABLE", 10), ("OK", 10))]))
        r = rep["rpcs"][0]
        self.assertEqual(r["reason"], "ATTEMPTS_EXHAUSTED")
        self.assertEqual(r["committed"], 5)
        self.assertEqual([a["start"] for a in r["attempts"]], [0, 110, 320, 630, 940])
        self.assertEqual([a["end"] for a in r["attempts"]], [10, 120, 330, 640, 950])
        self.assertEqual(r["end"], 950)
        self.assertTrue(all(a["outcome"] == "UNAVAILABLE" for a in r["attempts"]))
        # the second rpc succeeds on its retry and follows the same first backoff.
        self.assertEqual([(a["start"], a["end"]) for a in rep["rpcs"][1]["attempts"]],
                         [(0, 10), (110, 120)])
        self.assertEqual(rep["rpcs"][1]["reason"], "SUCCESS")

    def test_backoff_capped_at_max_backoff(self):
        rep = evaluate_case(case([rpc("r", *[("UNAVAILABLE", 1)] * 5)]))
        # 100, 200, then capped at 300 twice.
        starts = [a["start"] for a in rep["rpcs"][0]["attempts"]]
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertEqual(gaps, [101, 201, 301, 301])

    def test_jitter_factor_scales_backoff(self):
        cfg = {"retryPolicy": RETRY, "jitterFactor": 0.5}
        rep = evaluate_case(case([rpc("r", *[("UNAVAILABLE", 10)] * 5)], cfg))
        # floor(100*0.5)=50, floor(200*0.5)=100 -> starts 0, 60, 170.
        self.assertEqual([a["start"] for a in rep["rpcs"][0]["attempts"]][:3], [0, 60, 170])

    def test_tiny_jitter_retries_almost_immediately(self):
        cfg = {"retryPolicy": RETRY, "jitterFactor": 0.001}
        rep = evaluate_case(case([rpc("r", ("UNAVAILABLE", 5), ("OK", 5))], cfg))
        # floor(100 * 0.001) = 0 -> the retry goes out at the same millisecond.
        self.assertEqual([(a["start"], a["end"]) for a in rep["rpcs"][0]["attempts"]],
                         [(0, 5), (5, 10)])

    def test_max_attempts_capped_at_five(self):
        rep = evaluate_case(case([rpc("r", *[("UNAVAILABLE", 1)] * 6)]))
        self.assertEqual(len(rep["rpcs"][0]["attempts"]), 5)
        self.assertEqual(rep["rpcs"][0]["reason"], "ATTEMPTS_EXHAUSTED")

    def test_non_retryable_status_is_fatal(self):
        rep = evaluate_case(case([rpc("r", ("INTERNAL", 40))]))
        r = rep["rpcs"][0]
        self.assertEqual((r["status"], r["reason"], r["committed"]), ("INTERNAL", "FATAL_STATUS", 1))
        self.assertEqual(len(r["attempts"]), 1)

    def test_numeric_and_lowercase_status_accepted(self):
        rep = evaluate_case(case([rpc("r", (14, 10), ("unavailable", 10), ("Ok", 10))]))
        self.assertEqual([a["outcome"] for a in rep["rpcs"][0]["attempts"]],
                         ["UNAVAILABLE", "UNAVAILABLE", "OK"])

    def test_no_policy_single_attempt(self):
        rep = evaluate_case(case([rpc("r", ("UNAVAILABLE", 12))], config={}))
        r = rep["rpcs"][0]
        self.assertEqual(r["policy"], "none")
        self.assertEqual((r["status"], r["reason"], r["committed"]),
                         ("UNAVAILABLE", "FATAL_STATUS", 1))


class PushbackTest(unittest.TestCase):
    def test_positive_pushback_overrides_backoff_and_resets_sequence(self):
        spec = {"id": "r", "start": 0, "attempts": [
            {"status": "UNAVAILABLE", "latency": 10, "pushback": "400"},
            {"status": "UNAVAILABLE", "latency": 10},
            {"status": "OK", "latency": 10}]}
        rep = evaluate_case(case([spec]))
        # first retry waits the pushed-back 400ms; afterwards the backoff
        # sequence restarts from initialBackoff (100ms), not 200ms.
        self.assertEqual([a["start"] for a in rep["rpcs"][0]["attempts"]], [0, 410, 520])

    def test_negative_pushback_stops_retrying(self):
        spec = {"id": "r", "start": 0, "attempts": [
            {"status": "UNAVAILABLE", "latency": 5, "pushback": "-1"}]}
        rep = evaluate_case(case([spec]))
        r = rep["rpcs"][0]
        self.assertEqual((r["status"], r["reason"], r["committed"], r["end"]),
                         ("UNAVAILABLE", "PUSHBACK_STOP", 1, 5))

    def test_pushback_on_fatal_status_is_ignored(self):
        spec = {"id": "r", "start": 0, "attempts": [
            {"status": "INTERNAL", "latency": 5, "pushback": "1000"}]}
        rep = evaluate_case(case([spec]))
        r = rep["rpcs"][0]
        self.assertEqual((r["reason"], r["committed"]), ("FATAL_STATUS", 1))

    def test_unparseable_pushback_falls_back_to_backoff(self):
        spec = {"id": "r", "start": 0, "attempts": [
            {"status": "UNAVAILABLE", "latency": 10, "pushback": "soon"},
            {"status": "OK", "latency": 10}]}
        rep = evaluate_case(case([spec]))
        self.assertEqual([a["start"] for a in rep["rpcs"][0]["attempts"]], [0, 110])

    def test_missing_scripted_attempt_is_invalid(self):
        # the second failure schedules a third attempt, but no response is
        # scripted for it.
        with self.assertRaises(RetryConfigError):
            evaluate_case(case([rpc("r", ("UNAVAILABLE", 1), ("UNAVAILABLE", 1))]))


if __name__ == "__main__":
    unittest.main()