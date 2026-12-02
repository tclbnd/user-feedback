"""Smoke tests for basic RESP2 stream parsing."""
import json
import unittest
from pathlib import Path
from resp3router import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class TestRespSmoke(unittest.TestCase):
    def test_parses_basic_resp2_fixture(self):
        case = json.loads((FIXTURES / "basic_resp2.json").read_text(encoding="utf-8"))
        out = evaluate_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(out["frame_count"], 6)
        self.assertEqual(out["replies"][0], {"type": "simple_string", "value": "OK"})
        self.assertEqual(out["replies"][2], {"type": "integer", "value": 42})
        self.assertEqual(out["replies"][4], {"type": "null"})

    def test_rejects_truncated_bulk_string(self):
        out = evaluate_case({"name": "trunc", "raw": "$5\r\nhi\r\n"})
        self.assertFalse(out["valid"])
        self.assertTrue(out["error"])


if __name__ == "__main__":
    unittest.main()
