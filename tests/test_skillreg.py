"""Basic unit tests for skillreg."""
import json
import unittest
from pathlib import Path

from skillreg import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicSkillRegTest(unittest.TestCase):
    def test_basic_audit(self):
        case = json.loads((ROOT / "fixtures/basic_registry.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["load_order"], ["core_search", "doc_qa"])

    def test_basic_route(self):
        case = json.loads((ROOT / "fixtures/basic_registry.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["mode"], "scored")
        self.assertEqual(r1["candidates"][0]["skill_id"], "doc_qa")


if __name__ == "__main__":
    unittest.main()
