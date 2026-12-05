import unittest

from grpcretry import TokenBucket, evaluate_case

RETRY = {
    "maxAttempts": 3,
    "initialBackoff": "0.1s",
    "maxBackoff": "0.2s",
    "backoffMultiplier": 2,
    "retryableStatusCodes": ["UNAVAILABLE"],
}
THROTTLE = {"maxTokens": 2, "tokenRatio": 0.5}


def case(rpcs, config=None):
    return {"name": "t",
            "config": config if config is not None else
            {"retryPolicy": RETRY, "retryThrottling": THROTTLE},
            "rpcs": rpcs}


def spec(rpc_id, *attempts, start=0):
    return {"id": rpc_id, "start": start,
            "attempts": [{"status": s, "latency": lat} for s, lat in attempts]}


class TokenBucketTest(unittest.TestCase):
    def test_failure_drains_and_success_refills_with_cap(self):
        bucket = TokenBucket(max_tokens=3, token_ratio=0.5)
        self.assertEqual(bucket.snapshot(), 3)
        bucket.record_failure()
        bucket.record_failure()
        self.assertEqual(bucket.snapshot(), 1)
        bucket.record_failure()
        self.assertEqual(bucket.snapshot(), 0)
        self.assertFalse(bucket.available())
        bucket.record_failure()
        self.assertEqual(bucket.snapshot(), -1)
        bucket.record_success()
        self.assertEqual(bucket.snapshot(), -0.5)
        bucket.record_success()
        self.assertEqual(bucket.snapshot(), 0)
        for _ in range(10):
            bucket.record_success()
        self.assertEqual(bucket.snapshot(), 3)  # capped at maxTokens

    def test_token_ratio_truncated_to_three_decimals(self):
        bucket = TokenBucket(max_tokens=10, token_ratio=0.1239)
        # one success adds floor(0.1239 * 1000) = 123 milli-tokens.
        bucket.record_failure()
        bucket.record_success()
        self.assertEqual(bucket.snapshot(), 9.123)

    def test_zero_or_negative_effective_ratio_rejected(self):
        with self.assertRaises(ValueError):
            TokenBucket(max_tokens=10, token_ratio=0.0001)


class ThrottlingSimulationTest(unittest.TestCase):
    def test_new_rpcs_rejected_when_bucket_empty(self):
        # two single-attempt fatal failures drain the two tokens; the third rpc
        # never gets to send a request.
        rpcs = [spec("a", ("INTERNAL", 10)),
                spec("b", ("INTERNAL", 10), start=5),
                spec("c", ("OK", 10), start=20)]
        rep = evaluate_case(case(rpcs))
        c = next(r for r in rep["rpcs"] if r["id"] == "c")
        self.assertEqual((c["status"], c["reason"], c["committed"], c["end"]),
                         ("UNAVAILABLE", "THROTTLED", 0, 20))
        self.assertEqual(c["attempts"], [])
        self.assertEqual(rep["tokens"], 0)

    def test_throttled_rpc_does_not_change_the_bucket(self):
        rpcs = [spec("a", ("INTERNAL", 1)),
                spec("b", ("INTERNAL", 1)),
                spec("c", ("OK", 1), start=10),
                spec("d", ("OK", 1), start=11)]
        rep = evaluate_case(case(rpcs))
        # after two failed rpcs the bucket is at 0; c and d are both throttled
        # and must neither drain nor refill it.
        self.assertEqual(rep["tokens"], 0)
        self.assertEqual([r["reason"] for r in rep["rpcs"]],
                         ["FATAL_STATUS", "FATAL_STATUS", "THROTTLED", "THROTTLED"])

    def test_retries_of_accepted_rpc_are_not_throttled(self):
        # maxTokens=1: the single rpc's failure empties the bucket, but its
        # scheduled retries still go out; a later new rpc is rejected.
        config = {"retryPolicy": RETRY,
                  "retryThrottling": {"maxTokens": 1, "tokenRatio": 0.5}}
        rep = evaluate_case(case([spec("a", ("UNAVAILABLE", 10), ("UNAVAILABLE", 10),
                                       ("UNAVAILABLE", 10)),
                                  spec("b", ("OK", 10), start=1000)], config))
        a, b = rep["rpcs"]
        self.assertEqual(a["reason"], "ATTEMPTS_EXHAUSTED")
        self.assertEqual(len(a["attempts"]), 3)
        self.assertEqual(b["reason"], "THROTTLED")  # new rpc, bucket is empty
        # exactly one failure deduction happened for the whole failed rpc.
        self.assertEqual(rep["tokens"], 0)

    def test_failed_rpc_deducts_one_token_even_with_retries(self):
        rep = evaluate_case(case([spec("a", ("UNAVAILABLE", 10), ("OK", 10))]))
        # interim attempt keeps the initial snapshot; the final success
        # refills 0.5, ending at 2.5 (capped at maxTokens=2 on later rpcs).
        self.assertEqual([a["tokens"] for a in rep["rpcs"][0]["attempts"]], [2, 2])
        self.assertEqual(rep["tokens"], 2)

    def test_hedges_of_accepted_rpc_are_not_throttled(self):
        config = {"hedgingPolicy": {"maxAttempts": 3, "hedgingDelay": "0.05s",
                                    "nonFatalStatusCodes": ["UNAVAILABLE"]},
                  "retryThrottling": {"maxTokens": 1, "tokenRatio": 0.25}}
        rep = evaluate_case(case([spec("h", ("OK", 200), ("OK", 200), ("OK", 200))], config))
        rpc = rep["rpcs"][0]
        self.assertEqual([a["start"] for a in rpc["attempts"]], [0, 50, 100])

    def test_attempt_tokens_snapshot_after_response(self):
        # a fatal first attempt deducts one token; the bucket started at 2.
        rep = evaluate_case(case([spec("a", ("INTERNAL", 10))]))
        self.assertEqual(rep["rpcs"][0]["attempts"][0]["tokens"], 1)
        self.assertEqual(rep["tokens"], 1)

    def test_successful_rpc_tokens_capped(self):
        config = {"retryThrottling": {"maxTokens": 2, "tokenRatio": 1}}
        rep = evaluate_case(case([spec("a", ("OK", 1))], config))
        self.assertEqual(rep["rpcs"][0]["attempts"][0]["tokens"], 2)
        self.assertEqual(rep["tokens"], 2)

    def test_responses_before_dispatches_at_same_millisecond(self):
        # rpc a starts at t=0 and fails instantly at t=10, draining the only
        # token; rpc b's first attempt is dispatched at the same t=10 and must
        # see the already-empty bucket and be rejected.
        rpcs = [spec("a", ("INTERNAL", 10)),
                spec("b", ("OK", 5), start=10)]
        config = {"retryThrottling": {"maxTokens": 1, "tokenRatio": 0.5}}
        rep = evaluate_case(case(rpcs, config))
        self.assertEqual([r["reason"] for r in rep["rpcs"]],
                         ["FATAL_STATUS", "THROTTLED"])
        self.assertEqual(rep["tokens"], 0)


if __name__ == "__main__":
    unittest.main()