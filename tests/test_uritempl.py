"""Basic unit tests for uritempl."""
import json
import unittest
from pathlib import Path

from uritempl import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicUriTemplateTest(unittest.TestCase):
    def test_basic_route_expand_and_inspect(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(
            report["results"][0]["uri"],
            "https://api.example.com/v1/tenants/acme_corp/orders/ord-2026-01",
        )
        self.assertEqual(report["results"][0]["level"], 1)
        self.assertEqual(report["results"][1]["variables"], ["tenant", "order_id"])

    def test_basic_route_batch(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(
            report["results"][2]["uris"],
            [
                "https://api.example.com/v1/releases/v1.0~beta/items/alpha",
                "https://api.example.com/v1/releases/v1.0~beta/items/beta_2",
            ],
        )


if __name__ == "__main__":
    unittest.main()
