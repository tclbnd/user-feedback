"""Basic unit tests for probdetail."""
import json
import unittest
from pathlib import Path

from probdetail import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicProbDetailTest(unittest.TestCase):
    def test_basic_validate_and_render(self):
        case = json.loads((ROOT / "fixtures/basic_problem.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertEqual(r0["problem"]["type"], "about:blank")
        self.assertEqual(r0["problem"]["title"], "Not Found")
        self.assertEqual(r0["headers"]["Content-Type"], "application/problem+json")
        r1 = report["results"][1]
        self.assertEqual(r1["resolved_language"], "en")
        self.assertEqual(r1["problem"]["status"], 403)

    def test_basic_merge(self):
        case = json.loads((ROOT / "fixtures/basic_problem.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertEqual(r2["problem"]["problem_count"], 2)
        self.assertEqual(len(r2["problem"]["errors"]), 2)


if __name__ == "__main__":
    unittest.main()
