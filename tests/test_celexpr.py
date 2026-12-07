import json
import unittest
from pathlib import Path

from celexpr import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_rule_values(self):
        rows = load("basic_celexpr.json")["results"]
        self.assertEqual(rows[0]["result"], {"kind": "bool", "value": True})
        self.assertEqual(rows[1]["result"], {"kind": "int", "value": 4})
        self.assertEqual(rows[2]["result"]["value"], [6, 10, 16])
        self.assertEqual(rows[8]["result"]["value"], "/v1/orders?page=2")

    def test_errors(self):
        rows = load("basic_celexpr.json")["results"]
        self.assertEqual([r["error"] for r in rows[-3:]], ["NO_SUCH_KEY", "INDEX_OUT_OF_BOUNDS", "PARSE_ERROR"])
        self.assertIsNone(rows[-1]["type"])

    def test_empty_exprs_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "exprs": []})


if __name__ == "__main__":
    unittest.main()
