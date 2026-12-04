import json
import unittest
from pathlib import Path

from tokenbudget import evaluate_case


class BasicBudgetTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_budget.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        evs = rep["results"][0]["events"]
        self.assertEqual(evs[0]["reserved_tokens"], 2000)
        self.assertEqual(evs[0]["reserved_cost"], 3000)
        self.assertEqual(evs[2]["nodes"]["tenant"]["spent_tokens"], 2000)


if __name__ == "__main__":
    unittest.main()
