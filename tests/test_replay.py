import json
import unittest
from pathlib import Path

from loraserve import evaluate


class ReplayTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/basic_loraserve.json"
        self.data = json.loads(path.read_text(encoding="utf-8"))

    def test_single_request_finishes(self):
        result = evaluate(self.data)
        self.assertEqual(result["requests"]["a"], {"status": "completed", "generated": 2})
        self.assertEqual(result["ticks"][2]["completed"], ["a"])

    def test_initial_page_counts(self):
        pages = evaluate(self.data)["ticks"][0]["pages"]
        self.assertEqual((pages["kv"], pages["adapters"], pages["used"]), (1, 1, 2))

    def test_empty_request_list(self):
        self.data["requests"] = []
        self.assertEqual(evaluate(self.data)["ticks"], [])
