import json
import unittest
from pathlib import Path

from gitdag import GraphError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicQueryTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_gitdag.json")
        self.assertEqual([r["result"] for r in rep["results"]],
                         [True, False, ["a"], ["c", "m", "f2", "f1"], ["f1", "a", "r"]])

    def test_ancestor_includes_self(self):
        rep = evaluate_case({"name": "t", "commits": [{"id": "r", "parents": [], "time": 1}],
                             "queries": [{"op": "is_ancestor", "a": "r", "b": "r"}]})
        self.assertIs(rep["results"][0]["result"], True)

    def test_unknown_revision(self):
        with self.assertRaises(GraphError):
            evaluate_case({"name": "t", "commits": [{"id": "r", "parents": [], "time": 1}],
                           "queries": [{"op": "rev_list", "spec": "nope"}]})


if __name__ == "__main__":
    unittest.main()
