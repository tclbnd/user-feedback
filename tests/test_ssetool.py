"""Basic unit tests for ssetool."""
import json
import unittest
from pathlib import Path

from ssetool import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicSseToolTest(unittest.TestCase):
    def test_basic_chat_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_chat.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["message"]["content"], "Checking weather.")
        self.assertEqual(len(report["message"]["tool_calls"]), 1)
        self.assertEqual(report["message"]["tool_calls"][0]["arguments"], {"city": "Tokyo"})
        self.assertEqual(report["usage"]["total_tokens"], 164)

    def test_basic_sse_only_text_event(self):
        case = {
            "name": "simple_sse",
            "mode": "sse_only",
            "chunks": ["id: 1\nevent: notice\ndata: hello\n\n"],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["events"], [{"event": "notice", "data": "hello", "id": "1"}])
        self.assertEqual(report["sse"]["last_event_id"], "1")


if __name__ == "__main__":
    unittest.main()
