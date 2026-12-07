import json
import unittest
from pathlib import Path

from mongoq import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_matched_ids(self):
        rep = load("basic_mongoq.json")
        self.assertEqual([r["matched"] for r in rep["results"]],
                         [["p1", "p3"], ["p2"], ["p3"], ["p1", "p2", "p3"], ["p1", "p3"]])

    def test_projection(self):
        rep = load("basic_mongoq.json")
        self.assertEqual(rep["results"][0]["docs"][0], {"_id": "p1", "title": "Desk Lamp"})
        self.assertEqual(rep["results"][2]["docs"], [{"title": "Notebook"}])
        self.assertEqual(rep["results"][4]["docs"][1], {"_id": "p3", "brand": {"name": "Paperly"}})

    def test_duplicate_id_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "docs": [{"_id": "a"}, {"_id": "a"}], "queries": []})


if __name__ == "__main__":
    unittest.main()
