"""Basic unit tests for evalstat."""
import json
import unittest
from pathlib import Path

from evalstat import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicEvalStatTest(unittest.TestCase):
    def test_basic_text_match(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        tm = report["results"][0]
        self.assertEqual(tm["exact_match"], 0.5)
        self.assertEqual(tm["normalized_match"], 1.0)

    def test_basic_pass_at_1(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        pk = report["results"][1]
        self.assertEqual(pk["pass_at_k"]["1"], 0.5)


if __name__ == "__main__":
    unittest.main()
