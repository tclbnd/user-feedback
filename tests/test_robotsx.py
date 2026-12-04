"""Basic unit tests for robotsx."""
import json
import unittest
from pathlib import Path

from robotsx import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicRobotsXTest(unittest.TestCase):
    def test_basic_parse(self):
        case = json.loads((ROOT / "fixtures/basic_robots.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        parsed = report["results"][0]
        self.assertEqual(parsed["groups"][0]["user_agents"], ["*"])
        self.assertEqual(parsed["sitemaps"], ["https://example.com/sitemap.xml"])

    def test_basic_check(self):
        case = json.loads((ROOT / "fixtures/basic_robots.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        decisions = report["results"][1]["decisions"]
        self.assertFalse(decisions[0]["allowed"])
        self.assertTrue(decisions[1]["allowed"])
        self.assertTrue(decisions[2]["allowed"])


if __name__ == "__main__":
    unittest.main()
