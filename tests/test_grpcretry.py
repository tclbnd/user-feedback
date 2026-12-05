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


if __name__ == "__main__":
    unittest.main()
