import json
import unittest
from pathlib import Path

from toolcompat import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_schema_changes(self):
        rep = load("basic_toolcompat.json")
        self.assertEqual(rep["verdict"], "BREAKING")
        self.assertEqual([(c["path"], c["kind"]) for c in rep["changes"]],
                         [("/properties/lang", "REQUIRED_ADDED"), ("/properties/units", "PROPERTY_ADDED")])

    def test_call_results(self):
        rep = load("basic_toolcompat.json")
        codes = [[e["code"] for e in c["errors"]] for c in rep["calls"]]
        self.assertEqual(codes, [[], ["REQUIRED_MISSING"], ["TYPE_MISMATCH"], ["ENUM_MISMATCH"], ["OUT_OF_RANGE"]])
        self.assertEqual(rep["calls"][0]["args"]["units"], "metric")
        self.assertIsNone(rep["calls"][1]["args"])

    def test_root_must_be_object(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "old_schema": {"type": "array"}, "new_schema": {"type": "object"}, "calls": []})


if __name__ == "__main__":
    unittest.main()
