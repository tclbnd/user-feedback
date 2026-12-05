import json
import unittest
from pathlib import Path

from grpcretry import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

HEDGING = {
    "maxAttempts": 4,
    "hedgingDelay": "0.1s",
    "nonFatalStatusCodes": ["UNAVAILABLE"],
}


def case(rpcs, policy=None, throttling=None):
    config = {"hedgingPolicy": policy if policy is not None else HEDGING}
    if throttling is not None:
        config["retryThrottling"] = throttling
    return {"name": "t", "config": config, "rpcs": rpcs}


def spec(rpc_id, *attempts, start=0):
    normalized = []
    for attempt in attempts:
        item = {"status": attempt[0], "latency": attempt[1]}
        if len(attempt) > 2:
            item.update(attempt[2])
        normalized.append(item)
    return {"id": rpc_id, "start": start, "attempts": normalized}


class HedgingFixtureTest(unittest.TestCase):
    def test_hedging_fixture_report(self):
        rep = evaluate_case(json.loads((FIXTURES / "hedging_grpcretry.json").read_text(encoding="utf-8")))
        by_id = {r["id"]: r for r in rep["rpcs"]}
        self.assertTrue(all(r["policy"] == "hedging" for r in rep["rpcs"]))

        q1 = by_id["quote-1"]
        self.assertEqual((q1["status"], q1["reason"], q1["committed"], q1["end"]),
                         ("UNAVAILABLE", "ATTEMPTS_EXHAUSTED", 1, 220))
        self.assertEqual([(a["n"], a["start"], a["end"], a["outcome"]) for a in q1["attempts"]],
                         [(1, 0, 150, "UNAVAILABLE"), (2, 100, 220, "UNAVAILABLE")])

        q2 = by_id["quote-2"]
        self.assertEqual((q2["status"], q2["reason"], q2["committed"], q2["end"]),
                         ("OK", "SUCCESS", 2, 180))
        self.assertEqual([(a["outcome"], a["end"], a["tokens"]) for a in q2["attempts"]],
                         [("CANCELLED", 180, None), ("OK", 180, 9.5)])

        q3 = by_id["quote-3"]
        self.assertEqual((q3["status"], q3["reason"], q3["committed"]),
                         ("INTERNAL", "FATAL_STATUS", 2))

        q4 = by_id["quote-4"]
        self.assertEqual((q4["status"], q4["reason"], q4["committed"], q4["end"]),
                         ("UNAVAILABLE", "ATTEMPTS_EXHAUSTED", 1, 200))
        self.assertEqual(rep["tokens"], 7.5)


class HedgingScheduleTest(unittest.TestCase):
    def test_hedges_sent_on_fixed_schedule_and_capped(self):
        # all responses are slow, so hedges go out at 0, 100, 200, 300ms.
        r = case([spec("h", *[("OK", 1000)] * 4)])
        rep = evaluate_case(r)
        rpc = rep["rpcs"][0]
        self.assertEqual([a["start"] for a in rpc["attempts"]], [0, 100, 200, 300])
        self.assertEqual(len(rpc["attempts"]), 4)

    def test_max_attempts_capped_at_five(self):
        policy = dict(HEDGING, maxAttempts=9)
        rep = evaluate_case(case([spec("h", *[("OK", 500)] * 5)], policy=policy))
        self.assertEqual(len(rep["rpcs"][0]["attempts"]), 5)

    def test_zero_hedging_delay_dispatches_back_to_back(self):
        policy = dict(HEDGING, maxAttempts=3, hedgingDelay="0s")
        # instant non-fatal failure: response (phase 0) at t=0 runs before the
        # next hedge dispatch (phase 1), so the later hedges never go out.
        rep = evaluate_case(case([spec("h", *[("UNAVAILABLE", 0)] * 3)], policy=policy))
        self.assertEqual([a["start"] for a in rep["rpcs"][0]["attempts"]], [0])
        self.assertEqual(rep["rpcs"][0]["reason"], "ATTEMPTS_EXHAUSTED")

    def test_zero_delay_with_slow_first_attempt_fans_out_all_hedges(self):
        policy = dict(HEDGING, maxAttempts=3, hedgingDelay="0s")
        rep = evaluate_case(case([spec("h", ("OK", 100), ("OK", 100), ("OK", 50))], policy=policy))
        rpc = rep["rpcs"][0]
        self.assertEqual([a["start"] for a in rpc["attempts"]], [0, 0, 0])
        # a3 answers first at t=50 and commits; the other two are cancelled.
        self.assertEqual(rpc["committed"], 3)
        self.assertEqual([a["outcome"] for a in rpc["attempts"]],
                         ["CANCELLED", "CANCELLED", "OK"])
        self.assertTrue(all(a["end"] == 50 for a in rpc["attempts"]))

    def test_non_fatal_failure_stops_further_hedges(self):
        # a1 fails at t=50; the t=100 hedge must never be dispatched.
        rep = evaluate_case(case([spec("h", *[("UNAVAILABLE", 50)] * 2)]))
        self.assertEqual(len(rep["rpcs"][0]["attempts"]), 1)
        self.assertEqual((rep["rpcs"][0]["status"], rep["rpcs"][0]["reason"]),
                         ("UNAVAILABLE", "ATTEMPTS_EXHAUSTED"))

    def test_fatal_status_commits_and_cancels_outstanding(self):
        rep = evaluate_case(case([spec("h", ("OK", 500), ("INTERNAL", 30))]))
        rpc = rep["rpcs"][0]
        self.assertEqual((rpc["status"], rpc["reason"], rpc["committed"], rpc["end"]),
                         ("INTERNAL", "FATAL_STATUS", 2, 130))
        self.assertEqual([a["outcome"] for a in rpc["attempts"]], ["CANCELLED", "INTERNAL"])
        self.assertIsNone(rpc["attempts"][0]["tokens"])

    def test_first_failure_status_is_returned(self):
        # two in-flight attempts both fail non-fatally; the app receives the
        # status of the first failure while the rpc ends when the last one
        # settles.
        rep = evaluate_case(case([spec("h", ("UNAVAILABLE", 150), ("UNAVAILABLE", 100))]))
        rpc = rep["rpcs"][0]
        self.assertEqual((rpc["status"], rpc["reason"], rpc["committed"], rpc["end"]),
                         ("UNAVAILABLE", "ATTEMPTS_EXHAUSTED", 1, 200))

    def test_later_fatal_status_commits_rpc_even_after_hedge_blocked(self):
        # a1's non-fatal failure blocks hedging at t=150; the still in-flight a2
        # then hits a fatal status, which commits the rpc immediately.
        rep = evaluate_case(case([spec("h", ("UNAVAILABLE", 150), ("ABORTED", 100))]))
        rpc = rep["rpcs"][0]
        self.assertEqual((rpc["status"], rpc["reason"], rpc["committed"], rpc["end"]),
                         ("ABORTED", "FATAL_STATUS", 2, 200))

    def test_pushback_on_any_attempt_stops_hedging(self):
        # pushback rides on a fatal status: pushback still wins and merely
        # stops further hedges, no cancellation of the in-flight attempt.
        rep = evaluate_case(case([spec("h", ("UNAVAILABLE", 150),
                                       ("INTERNAL", 100, {"pushback": "2000"}))]))
        rpc = rep["rpcs"][0]
        self.assertEqual((rpc["status"], rpc["reason"], rpc["committed"], rpc["end"]),
                         ("UNAVAILABLE", "ATTEMPTS_EXHAUSTED", 1, 200))
        self.assertEqual([a["outcome"] for a in rpc["attempts"]],
                         ["UNAVAILABLE", "INTERNAL"])
        self.assertEqual(len(rpc["attempts"]), 2)

    def test_default_non_fatal_codes_is_empty(self):
        policy = {"maxAttempts": 3, "hedgingDelay": "0.1s"}
        rep = evaluate_case(case([spec("h", *[("UNAVAILABLE", 50)] * 3)], policy=policy))
        self.assertEqual((rep["rpcs"][0]["status"], rep["rpcs"][0]["reason"]),
                         ("UNAVAILABLE", "FATAL_STATUS"))

    def test_cancelled_attempts_carry_no_tokens(self):
        rep = evaluate_case(case([spec("h", ("OK", 400), ("OK", 400), ("OK", 40),
                                       ("OK", 400))],
                                 throttling={"maxTokens": 5, "tokenRatio": 0.5}))
        rpc = rep["rpcs"][0]
        # a3 wins at t=240; the t=300 hedge timer is discarded and a1/a2 are
        # cancelled, so only three attempts ever exist.
        self.assertEqual((rpc["committed"], rpc["end"]), (3, 240))
        self.assertEqual(len(rpc["attempts"]), 3)
        # the success refill is capped at maxTokens, so the snapshot stays 5.
        self.assertEqual([a["tokens"] for a in rpc["attempts"]], [None, None, 5])

    def test_multiple_hedged_rpcs_keep_rpc_index_order(self):
        rep = evaluate_case(case([spec("h1", ("OK", 500), ("OK", 30)),
                                  spec("h2", ("OK", 500), ("OK", 30))]))
        for rpc in rep["rpcs"]:
            self.assertEqual([a["start"] for a in rpc["attempts"]], [0, 100])
            self.assertEqual(rpc["committed"], 2)
            self.assertEqual([a["outcome"] for a in rpc["attempts"]],
                             ["CANCELLED", "OK"])


if __name__ == "__main__":
    unittest.main()