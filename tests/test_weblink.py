"""Basic unit tests for weblink."""
import json
import unittest
from pathlib import Path

from weblink import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicWebLinkTest(unittest.TestCase):
    def test_basic_parse_and_index(self):
        case = json.loads((ROOT / "fixtures/basic_links.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertEqual(len(r0["links"]), 2)
        self.assertEqual(r0["links"][0]["target"], "https://api.example.com/v1/items?page=2")
        self.assertEqual(r0["links"][0]["rels"], ["next"])
        self.assertIn("last", r0["index"]["by_rel"])

    def test_basic_query(self):
        case = json.loads((ROOT / "fixtures/basic_links.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["count"], 1)
        self.assertEqual(r1["links"][0]["target"], "https://api.example.com/v1/items?page=9")


if __name__ == "__main__":
    unittest.main()
