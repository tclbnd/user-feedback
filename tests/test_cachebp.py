import json
import unittest
from pathlib import Path

from cachebp import PlanError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicBillingTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_cachebp.json")
        self.assertEqual([t["hit_block"] for t in rep["turns"]], [None, "tools", "tools"])
        self.assertEqual([t["write_5m_tokens"] for t in rep["turns"]], [2300, 0, 0])
        self.assertEqual([t["cost"] for t in rep["turns"]], [0.008985, 0.0021, 0.00282])
        self.assertEqual(rep["totals"]["cost"], 0.013905)
        self.assertIsNone(rep["plan"])

    def test_missing_pricing(self):
        with self.assertRaises(PlanError):
            evaluate_case({"name": "t", "turns": [{"at": 0, "blocks": [{"id": "a", "tokens": 5, "hash": "h"}]}]})


if __name__ == "__main__":
    unittest.main()
