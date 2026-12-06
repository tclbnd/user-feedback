import json
import unittest
from pathlib import Path

from crdttext import evaluate_case

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class PreviewTests(unittest.TestCase):
    def test_editor_preview(self):
        data = json.loads((FIXTURES / "basic_crdttext.json").read_text(encoding="utf-8"))
        report = evaluate_case(data)
        self.assertTrue(report["converged"])
        self.assertEqual(report["replicas"], [
            {"replica": name, "text": "你好!", "clock": 4, "pending": 0,
             "spans": [{"text": "你好", "marks": {"bold": True}}, {"text": "!", "marks": {}}]}
            for name in data["replicas"]
        ])

    def test_empty_replica(self):
        data = {"name": "blank", "replicas": ["solo"], "ops": [], "deliveries": {}}
        self.assertEqual(evaluate_case(data)["replicas"], [
            {"replica": "solo", "text": "", "clock": 0, "pending": 0, "spans": []},
        ])

    def test_redelivery_of_applied_insert(self):
        data = {"name": "again", "replicas": ["solo"],
                "ops": [{"id": "1@solo", "type": "insert", "after": None, "char": "字"}],
                "deliveries": {"solo": ["1@solo", "1@solo"]}}
        self.assertEqual(evaluate_case(data)["replicas"][0]["text"], "字")
