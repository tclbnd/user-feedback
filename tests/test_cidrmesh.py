"""Basic unit tests for cidrmesh."""
import json
import unittest
from pathlib import Path

from cidrmesh import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCidrMeshTest(unittest.TestCase):
    def test_basic_parse_and_lookup(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["network"], "10.0.0.0/24")
        self.assertEqual(r[0]["address_count"], 256)
        self.assertEqual(r[1]["matches"][0]["route_id"], "r2")
        self.assertEqual(r[1]["matches"][1]["route_id"], "r1")

    def test_basic_summarize_and_exclude(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[2]["cidrs"], ["10.0.0.0/24", "10.0.2.0/24"])
        self.assertEqual(r[3]["cidrs"], ["10.0.2.0/24"])


if __name__ == "__main__":
    unittest.main()
