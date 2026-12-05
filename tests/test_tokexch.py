import json
import unittest
from pathlib import Path

from tokexch import ExchangeError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class ImpersonationTest(unittest.TestCase):
    def test_basic_exchange(self):
        rep = load("basic_tokexch.json")
        self.assertEqual([r["error"] for r in rep["results"]], [None, "invalid_scope", "invalid_target", None, None])
        first = rep["results"][0]["token"]
        self.assertEqual((first["id"], first["sub"], first["scope"], first["exp"]), ("issued-1", "alice", "orders:read", 3700))
        self.assertEqual(rep["issued"], 3)

    def test_audience_sorted(self):
        rep = load("basic_tokexch.json")
        self.assertEqual(rep["results"][4]["token"]["aud"], ["https://billing.example.com", "https://orders.example.com"])
        self.assertIsNone(rep["results"][3]["token"]["aud"])

    def test_schema_rejects_reserved_id(self):
        with self.assertRaises(ExchangeError):
            evaluate_case({"name": "t", "policy": {"targets": ["a"]},
                           "tokens": {"issued-1": {"sub": "x", "scope": "", "iat": 0, "exp": 1}},
                           "requests": [{"subject_token": "issued-1", "now": 0}]})


if __name__ == "__main__":
    unittest.main()
