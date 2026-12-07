import json
import unittest
from pathlib import Path

from outliercb import OutlierError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))["result"]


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
