"""Basic unit tests for gqlguard."""
import json
import unittest
from pathlib import Path

from gqlguard import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicGqlGuardTest(unittest.TestCase):
    def test_basic_query_depth_and_complexity(self):
        case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["allowed"])
        self.assertEqual(r0["depth"], 2)
        self.assertEqual(r0["complexity"], 3)
        self.assertEqual(r0["resolved_fields"], ["user", "user.id", "user.name"])

    def test_basic_fragment_spread(self):
        case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["allowed"])
        self.assertEqual(r1["used_fragments"], ["UserCore"])
        self.assertEqual(r1["depth"], 2)


if __name__ == "__main__":
    unittest.main()
