"""Basic unit tests for fwdchain."""
import json
import unittest
from pathlib import Path

from fwdchain import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicFwdchainTest(unittest.TestCase):
    def test_basic_forwarded_single_hop(self):
        case = json.loads((ROOT / "fixtures/basic_chain.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["source"], "forwarded")
        self.assertEqual(r0["client_ip"], "198.51.100.17")
        self.assertEqual(r0["proto"], "https")
        self.assertEqual(r0["host"], "api.example.com")

    def test_basic_xff_fallback(self):
        case = json.loads((ROOT / "fixtures/basic_chain.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["source"], "x-forwarded")
        self.assertEqual(r1["client_ip"], "203.0.113.42")
        self.assertEqual(r1["trusted_hops"], 1)


if __name__ == "__main__":
    unittest.main()
