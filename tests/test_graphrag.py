import json
import unittest
from pathlib import Path

from graphrag import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_seed_and_direct_neighbours(self):
        q1 = load("basic_graphrag.json")["queries"][0]
        rows = {e["id"]: e for e in q1["entities"]}
        self.assertEqual(q1["entities"][0], {"id": "art1165", "hops": 0, "score": 1.0})
        self.assertEqual(rows["fault"]["hops"], 1)
        self.assertEqual(rows["art1179"]["hops"], 1)

    def test_context_respects_budget(self):
        for query, budget in zip(load("basic_graphrag.json")["queries"], (200, 40)):
            self.assertLessEqual(query["used_tokens"], budget)
            self.assertEqual(query["used_tokens"], sum(c["tokens"] for c in query["context"]))

    def test_unknown_relation_endpoint(self):
        doc = {"name": "t", "entities": [{"id": "a", "text": "x"}], "chunks": [], "communities": [], "queries": [],
               "relations": [{"id": "r", "source": "a", "target": "b", "weight": 1, "text": "y"}]}
        with self.assertRaises(CaseError):
            evaluate_case(doc)


if __name__ == "__main__":
    unittest.main()
