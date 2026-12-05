import json
import unittest
from pathlib import Path

from evmerge import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def start():
    return {"type": "message_start", "message": {"id": "m", "model": "x", "usage": {"input_tokens": 1, "output_tokens": 0}}}


class BasicStreamTest(unittest.TestCase):
    def test_single_text_block(self):
        rep = load("basic_evmerge.json")
        self.assertEqual(rep["status"], "complete")
        self.assertEqual(rep["message"]["content"], [{"index": 0, "type": "text", "text": "订单 A-1024 已发货。"}])
        self.assertEqual(rep["message"]["usage"], {"input_tokens": 12, "output_tokens": 9})

    def test_missing_message_start(self):
        rep = evaluate_case({"name": "t", "events": [{"type": "ping"}, {"type": "message_stop"}]})
        self.assertEqual((rep["status"], rep["error_code"], rep["error_index"]), ("error", "MISSING_MESSAGE_START", 1))

    def test_delta_type_mismatch(self):
        rep = evaluate_case({"name": "t", "events": [
            start(),
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "reasoning_delta", "reasoning": "x"}},
        ]})
        self.assertEqual((rep["error_code"], rep["error_index"]), ("DELTA_TYPE_MISMATCH", 2))


if __name__ == "__main__":
    unittest.main()
