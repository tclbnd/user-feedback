import json
import unittest
from pathlib import Path

from grpcretry import RetryConfigError, evaluate_case, parse_duration

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicScheduleTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_grpcretry.json")
        self.assertEqual([(r["id"], r["status"], r["reason"], r["committed"], r["end"]) for r in rep["rpcs"]],
                         [("get-1", "OK", "SUCCESS", 2, 250), ("get-2", "OK", "SUCCESS", 1, 115),
                          ("put-1", "INTERNAL", "FATAL_STATUS", 1, 540)])
        self.assertEqual([(a["start"], a["end"]) for a in rep["rpcs"][0]["attempts"]], [(0, 30), (230, 250)])
        self.assertIsNone(rep["tokens"])

    def test_duration(self):
        self.assertEqual(parse_duration("0.2s"), 200)
        self.assertEqual(parse_duration("1s"), 1000)

    def test_unknown_status(self):
        with self.assertRaises(RetryConfigError):
            evaluate_case({"name": "t", "config": {}, "rpcs": [{"id": "a", "start": 0,
                                                               "attempts": [{"status": "TIMEOUT", "latency": 1}]}]})

    def test_strict_fixture_full_timeline(self):
        rep = load("strict_grpcretry.json")
        by_id = {r["id"]: r for r in rep["rpcs"]}

        # exponential backoff with jitter 0.8: floor(100*.8)=80, floor(200*.8)=160,
        # floor(300*.8)=240.
        list1 = by_id["list-1"]
        self.assertEqual([(a["n"], a["start"], a["end"]) for a in list1["attempts"]],
                         [(1, 0, 20), (2, 100, 120), (3, 280, 300), (4, 540, 550)])
        self.assertEqual((list1["status"], list1["reason"], list1["committed"]),
                         ("OK", "SUCCESS", 4))

        # 400ms pushback overrides backoff and resets the sequence to 100ms.
        list2 = by_id["list-2"]
        self.assertEqual([a["start"] for a in list2["attempts"]], [50, 460, 550])
        self.assertEqual(list2["reason"], "SUCCESS")

        # negative pushback stops retrying immediately.
        self.assertEqual((by_id["list-3"]["reason"], by_id["list-3"]["committed"]),
                         ("PUSHBACK_STOP", 1))
        # non-retryable status is fatal.
        self.assertEqual((by_id["list-4"]["status"], by_id["list-4"]["reason"]),
                         ("DEADLINE_EXCEEDED", "FATAL_STATUS"))
        # maxAttempts 6 is capped at 5.
        self.assertEqual(len(by_id["list-5"]["attempts"]), 5)
        self.assertEqual(by_id["list-5"]["reason"], "ATTEMPTS_EXHAUSTED")
        # shared token bucket: 17.5 = 20 - 3 failures + 2 * 0.5 success refill.
        self.assertEqual(rep["tokens"], 17.5)


if __name__ == "__main__":
    unittest.main()
