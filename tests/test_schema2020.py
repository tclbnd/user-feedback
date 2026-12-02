"""Basic unit tests for schema2020."""
import json
import unittest
from pathlib import Path

from schema2020 import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicSchemaTest(unittest.TestCase):
    def test_basic_tool_call_valid(self):
        case = json.loads((ROOT / "fixtures/basic_tool_call.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["schema_valid"])
        self.assertTrue(rep["results"][0]["valid"])
        self.assertEqual(rep["results"][0]["evaluated_properties"], ["retries", "tool"])

    def test_basic_tool_call_missing_required(self):
        case = json.loads((ROOT / "fixtures/basic_tool_call.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["schema_valid"])
        self.assertFalse(rep["results"][1]["valid"])
        self.assertEqual(rep["valid_count"], 1)


if __name__ == "__main__":
    unittest.main()
