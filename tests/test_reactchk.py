"""Basic unit tests for reactchk."""
import json
import unittest
from pathlib import Path

from reactchk import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicReactChkTest(unittest.TestCase):
    def test_basic_linear_trace(self):
        case = json.loads((ROOT / "fixtures/basic_trace.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["valid_trace"])
        self.assertFalse(r0["circuit_broken"])
        self.assertEqual(r0["tool_calls_count"], 1)

    def test_basic_compression_stats(self):
        case = json.loads((ROOT / "fixtures/basic_trace.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        st = report["results"][0]["compression_stats"]
        self.assertEqual(st["original_steps"], 5)
        self.assertEqual(st["effective_steps"], 5)
        self.assertEqual(st["saved_steps"], 0)


if __name__ == "__main__":
    unittest.main()
