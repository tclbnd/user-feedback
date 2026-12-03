"""Basic unit tests for corsgate."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from corsgate import evaluate_case  # noqa: E402


class BasicCorsGateTest(unittest.TestCase):
    def test_basic_origin_and_simple_request(self):
        case = json.loads((ROOT / "fixtures/basic_cors.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertTrue(r[0]["valid"])
        self.assertTrue(r[0]["same_origin"])
        self.assertEqual(r[1]["kind"], "same_origin")
        self.assertEqual(r[1]["headers"], {})
        self.assertEqual(r[2]["kind"], "cors_simple")
        self.assertEqual(r[2]["headers"]["Access-Control-Allow-Origin"], "https://app.example.com")

    def test_basic_preflight(self):
        case = json.loads((ROOT / "fixtures/basic_cors.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r3 = report["results"][3]
        self.assertEqual(r3["kind"], "cors_preflight")
        self.assertTrue(r3["allowed"])
        self.assertEqual(r3["status"], 204)
        self.assertEqual(r3["vary"], ["Origin", "Access-Control-Request-Method", "Access-Control-Request-Headers"])


if __name__ == "__main__":
    unittest.main()
