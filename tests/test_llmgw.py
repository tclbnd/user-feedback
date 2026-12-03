"""Basic unit tests for llmgw."""
import json
import unittest
from pathlib import Path

from llmgw import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicLLMGwTest(unittest.TestCase):
    def test_basic_exact_route_and_billing(self):
        case = json.loads((ROOT / "fixtures/basic_gateway.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["status"], 200)
        self.assertEqual(r0["upstream"], "u_main")
        self.assertEqual(r0["cost_pico"]["total"], 750_000_000)

    def test_basic_summary_totals(self):
        case = json.loads((ROOT / "fixtures/basic_gateway.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        s = rep["results"][2]
        self.assertEqual(s["op"], "summary")
        self.assertEqual(s["billing"]["total"]["total"], 1_850_000_000)
        self.assertTrue(s["billing"]["reconciled"])


if __name__ == "__main__":
    unittest.main()
