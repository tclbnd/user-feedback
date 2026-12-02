import json
import unittest
from pathlib import Path

from pgwireproxy import inspect_session

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class BasicPgWireTest(unittest.TestCase):
    def test_basic_simple_query_fixture(self):
        spec = json.loads((FIXTURES / "basic_simple_query.json").read_text(encoding="utf-8"))
        out = inspect_session(spec)
        self.assertTrue(out["valid"])
        self.assertEqual(out["summary"]["protocol_version"], "3.0")
        self.assertEqual(out["summary"]["query_count"], 1)
        self.assertEqual(out["summary"]["tx_status"], "I")

    def test_rejects_empty_segments(self):
        out = inspect_session({"name": "empty", "segments": []})
        self.assertFalse(out["valid"])
        self.assertTrue(out["error"])


if __name__ == "__main__":
    unittest.main()
