"""Basic unit tests for prompttpl."""
import json
import unittest
from pathlib import Path

from prompttpl import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicPromptTplTest(unittest.TestCase):
    def test_basic_render(self):
        case = json.loads((ROOT / "fixtures/basic_prompt.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["messages"][0]["role"], "system")
        self.assertIn("BILLING", r0["messages"][0]["content"])
        self.assertEqual(len(r0["fingerprint"]), 64)

    def test_basic_inspect(self):
        case = json.loads((ROOT / "fixtures/basic_prompt.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["dependencies"]["all_vars"], ["dept", "user_name"])


if __name__ == "__main__":
    unittest.main()
