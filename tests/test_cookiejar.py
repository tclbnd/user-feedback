"""Basic unit tests for cookiejarlib."""
import json
import unittest
from pathlib import Path

from cookiejarlib import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCookieJarTest(unittest.TestCase):
    def test_basic_cookie_receive_and_send(self):
        case = json.loads((ROOT / "fixtures/basic_cookie.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][2]["header"], "session=tok_01; theme=dark")
        self.assertEqual(report["results"][3]["header"], "theme=dark")

    def test_basic_cookie_snapshot(self):
        case = json.loads((ROOT / "fixtures/basic_cookie.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        snap = report["results"][4]
        self.assertEqual(snap["count"], 2)
        self.assertEqual([c["name"] for c in snap["cookies"]], ["session", "theme"])


if __name__ == "__main__":
    unittest.main()
