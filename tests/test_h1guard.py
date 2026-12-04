"""Basic unit tests for h1guard."""
import json
import unittest
from pathlib import Path

from h1guard import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicH1GuardTest(unittest.TestCase):
    def test_basic_get_request(self):
        case = json.loads((ROOT / "fixtures/basic_h1guard.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual((r0["method"], r0["target"], r0["host"]), ("GET", "/health", "api.example.com"))

    def test_basic_post_content_length(self):
        case = json.loads((ROOT / "fixtures/basic_h1guard.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual((r1["framing"], r1["body_length"], r1["body_text"]), ("content_length", 11, "hello world"))


if __name__ == "__main__":
    unittest.main()
