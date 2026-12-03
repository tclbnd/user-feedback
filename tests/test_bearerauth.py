"""Basic unit tests for bearerauth."""
import json
import unittest
from pathlib import Path

from bearerauth import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicBearerAuthTest(unittest.TestCase):
    def test_basic_header_authorization(self):
        case = json.loads((ROOT / "fixtures/basic_bearer.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["allowed"])
        self.assertEqual(r0["status"], 200)
        self.assertEqual(r0["sub"], "alice")

    def test_basic_query_extraction(self):
        case = json.loads((ROOT / "fixtures/basic_bearer.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["source"], "query")
        self.assertEqual(r1["token"], "tok_basic_02")


if __name__ == "__main__":
    unittest.main()
