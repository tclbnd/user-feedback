import json
import unittest
from pathlib import Path

from hclparse import evaluate_case

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class PreviewTests(unittest.TestCase):
    def test_service_preview(self):
        data = json.loads((FIXTURES / "basic_hclparse.json").read_text(encoding="utf-8"))
        report = evaluate_case(data)
        self.assertTrue(report["valid"])
        published, preview = (row["value"] for row in report["results"])
        self.assertEqual(published["attributes"], {"title": "检索服务", "active": True})
        self.assertEqual(published["blocks"], [
            {"type": "service", "labels": ["query"],
             "attributes": {"retries": 2, "labels": ["public", "search"]}, "blocks": []},
        ])
        self.assertEqual(preview["attributes"], {"title": "预览服务", "retries": 2})

    def test_comment_only_source(self):
        result = evaluate_case({"name": "draft", "cases": [{"id": "empty", "source": "# 草稿\n"}]})
        self.assertEqual(result["results"][0]["value"], {"attributes": {}, "blocks": []})

    def test_unknown_variable(self):
        result = evaluate_case({"name": "draft", "cases": [{"id": "preview", "source": "tier = var.tier"}]})
        self.assertEqual(result["results"], [{"id": "preview", "ok": False, "error": "UNDEFINED_VARIABLE"}])
