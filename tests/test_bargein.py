import json
import unittest
from pathlib import Path

from bargein import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_truncated_reply_keeps_heard_text(self):
        rep = load("basic_bargein.json")
        reply = rep["context"][1]
        self.assertEqual((reply["status"], reply["text"], reply["audio_end_ms"]),
                         ("truncated", "Your order ships on Frid", 1200))
        self.assertEqual(rep["barge_ins"], [{"event_id": "v2", "response_ids": ["r1"]}])

    def test_short_speech_is_ignored(self):
        rep = load("basic_bargein.json")
        self.assertEqual(rep["ignored"], [{"index": 6, "type": "speech", "reason": "TOO_SHORT"}])
        self.assertEqual([x["type"] for x in rep["context"]],
                         ["message", "message", "function_call", "function_call_output", "message"])

    def test_events_required(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "events": []})


if __name__ == "__main__":
    unittest.main()
