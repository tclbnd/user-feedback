import json
import unittest
from pathlib import Path

from entgraph import GraphError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicGraphTest(unittest.TestCase):
    def test_basic_merge_and_attributes(self):
        rep = load("basic_entgraph.json")
        self.assertEqual([e["entity_id"] for e in rep["entities"]], ["org:acme", "person:alice", "person:bob"])
        alice = rep["entities"][1]
        self.assertEqual(alice["members"], ["person:alice", "person:alice_w"])
        self.assertEqual(alice["attributes"]["email"]["value"], "alice@acme.example")

    def test_basic_edges_and_query(self):
        rep = load("basic_entgraph.json")
        self.assertEqual([(e["src"], e["rel"], e["dst"]) for e in rep["edges"]],
                         [("person:alice", "knows", "person:bob"), ("person:alice", "works_at", "org:acme")])
        self.assertEqual([n["entity_id"] for n in rep["queries"][0]["nodes"]], ["org:acme", "person:bob"])

    def test_rejects_unknown_edge_endpoint(self):
        with self.assertRaises(GraphError):
            evaluate_case({"name": "t", "entities": [{"entity_id": "a", "type": "T"}],
                           "edges": [{"src": "a", "rel": "r", "dst": "b"}]})


if __name__ == "__main__":
    unittest.main()
