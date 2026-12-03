"""Basic unit tests for jpathq."""
import json
import unittest
from pathlib import Path

from jpathq import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicJPathQTest(unittest.TestCase):
    def test_basic_queries(self):
        case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["count"], 1)
        self.assertEqual(r0["matches"][0]["value"], "Alpha")

    def test_basic_slice_and_filter(self):
        case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r1, r2 = rep["results"][1], rep["results"][2]
        self.assertEqual([m["value"] for m in r1["matches"]], [10, 20])
        self.assertEqual([m["value"]["title"] for m in r2["matches"]], ["Beta"])


if __name__ == "__main__":
    unittest.main()
