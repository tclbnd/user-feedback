import json
import unittest
from pathlib import Path

from retenet import evaluate


class ReplayTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/basic_retenet.json"
        self.data = json.loads(path.read_text(encoding="utf-8"))

    def test_single_condition(self):
        self.assertEqual(evaluate(self.data)["fired"],
                         [{"rule": "member-offer", "facts": ["order-8"], "recency": [1]}])

    def test_working_memory_order(self):
        self.data["ops"].pop()
        result = evaluate(self.data)
        self.assertEqual(result["fired"], [])
        self.assertEqual([row["id"] for row in result["facts"]], ["order-8", "order-9"])

    def test_empty_tape(self):
        self.data["ops"].clear()
        self.assertEqual(evaluate(self.data)["stats"]["beta_tokens"], 0)
