import json
import unittest
from pathlib import Path

from evalrater import EvalRaterError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicAuditTest(unittest.TestCase):
    def test_basic_fixture_agreement(self):
        rep = load("basic_evalrater.json")
        self.assertEqual(rep["alpha"]["value"], 0.397906)
        self.assertEqual(rep["alpha"]["units"], 8)
        self.assertEqual(rep["fleiss"]["value"], 0.371728)
        self.assertEqual(rep["fleiss"]["raters"], 3)

    def test_basic_fixture_labels(self):
        rep = load("basic_evalrater.json")
        self.assertEqual([it["label"] for it in rep["dawid_skene"]["items"]],
                         ["helpful", "partial", "unhelpful", "helpful", "partial", "unhelpful", "helpful", "unhelpful"])
        self.assertEqual(rep["dawid_skene"]["changed"], [])

    def test_undeclared_label(self):
        case = {"name": "t", "categories": ["a", "b"], "raters": ["x", "y"],
                "items": [{"id": "i1", "labels": ["a", "c"]}]}
        with self.assertRaises(EvalRaterError):
            evaluate_case(case)


if __name__ == "__main__":
    unittest.main()
