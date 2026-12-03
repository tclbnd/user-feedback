"""Basic unit tests for rateledger."""
import json
import unittest
from pathlib import Path

from rateledger import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicRateLedgerTest(unittest.TestCase):
    def test_basic_parse_and_check(self):
        case = json.loads((ROOT / "fixtures/basic_ledger.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r = rep["results"]
        self.assertEqual(r[0]["epoch_ms"], 1735689600500)
        self.assertTrue(r[1]["allowed"])
        self.assertEqual(r[1]["status"], 200)

    def test_basic_reject_and_headers(self):
        case = json.loads((ROOT / "fixtures/basic_ledger.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r3 = rep["results"][3]
        self.assertFalse(r3["allowed"])
        self.assertEqual(r3["status"], 429)
        self.assertIn("Retry-After", r3["headers"])


if __name__ == "__main__":
    unittest.main()
