"""Basic unit tests for cspolicy."""
import json
import unittest
from pathlib import Path

from cspolicy import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCSPolicyTest(unittest.TestCase):
    def test_basic_parse(self):
        case = json.loads((ROOT / "fixtures/basic_csp.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        pol = report["results"][0]["policies"][0]
        self.assertEqual(pol["directives"]["default-src"], ["'self'"])

    def test_basic_evaluate(self):
        case = json.loads((ROOT / "fixtures/basic_csp.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        decs = report["results"][1]["decisions"]
        self.assertTrue(decs[0]["allowed"])
        self.assertTrue(decs[1]["allowed"])
        self.assertFalse(decs[2]["allowed"])
        self.assertTrue(decs[2]["blocked"])


if __name__ == "__main__":
    unittest.main()
