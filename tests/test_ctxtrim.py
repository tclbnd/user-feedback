"""Basic unit tests for ctxtrim."""
import json
import unittest
from pathlib import Path

from ctxtrim import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCtxTrimTest(unittest.TestCase):
    def test_basic_estimate(self):
        case = json.loads((ROOT / "fixtures/basic_context.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["op"], "estimate")
        self.assertEqual(r0["message_count"], 3)
        self.assertEqual(r0["total_tokens"], 30)

    def test_basic_fifo_trim(self):
        case = json.loads((ROOT / "fixtures/basic_context.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r1 = rep["results"][1]
        self.assertEqual(r1["dropped_message_ids"], ["u1"])
        self.assertEqual([m["id"] for m in r1["messages"]], ["sys1", "a1", "u2"])
        self.assertEqual(r1["total_tokens"], 26)


if __name__ == "__main__":
    unittest.main()
