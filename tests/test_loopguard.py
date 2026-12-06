import json
import unittest
from pathlib import Path

from loopguard import evaluate_case, input_hash

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicGuardTest(unittest.TestCase):
    def test_basic_decisions(self):
        rep = load("basic_loopguard.json")
        self.assertEqual([r["decision"] for r in rep["results"]], ["ALLOW", "ALLOW", "CACHED", "ALLOW", "ALLOW", "DENY", "ALLOW"])
        self.assertEqual(rep["results"][5]["code"], "STEP_TOKENS_EXCEEDED")
        self.assertEqual(rep["summary"], {"locked": False, "lock_code": None, "calls_used": 4, "tokens_used": 4300,
                                          "cache_hits": 1, "denied": 1})

    def test_input_hash(self):
        self.assertEqual(input_hash({"order_id": "O-77"}),
                         "d91ad33ba18bb270391964d88f1d79a7f5208ff41cea959170f30369119507f1")
