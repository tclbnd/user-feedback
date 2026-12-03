"""Basic unit tests for qparse."""
import json
import unittest
from pathlib import Path

from qparse import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicQParseTest(unittest.TestCase):
    def test_basic_boolean_search(self):
        case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["canonical"], "(title:rag AND body:vector)")
        self.assertEqual(r0["matched_ids"], ["d1"])

    def test_basic_date_range_and_wildcard(self):
        case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["matched_ids"], ["d1", "d2"])
        r2 = report["results"][2]
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["matched_ids"], ["d2"])


if __name__ == "__main__":
    unittest.main()
