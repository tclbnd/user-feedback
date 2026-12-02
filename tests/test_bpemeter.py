"""Basic unit tests for bpemeter."""
import json
import unittest
from pathlib import Path

from bpemeter import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicBpeTest(unittest.TestCase):
    def test_basic_ascii_encode_decode(self):
        case = json.loads((ROOT / "fixtures/basic_ascii.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][0]["tokens"], ["hi"])
        self.assertEqual(report["results"][1]["text"], "hi")

    def test_basic_ascii_chat_budget(self):
        case = json.loads((ROOT / "fixtures/basic_ascii.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][2]["total_tokens"], 8)
        self.assertFalse(report["results"][2]["truncated"])


if __name__ == "__main__":
    unittest.main()
