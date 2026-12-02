"""Basic unit tests for httpcache starter."""
import json
import unittest
from pathlib import Path

from httpcache import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicHttpCacheTest(unittest.TestCase):
    def test_basic_fresh_cache_hit(self):
        case = json.loads((ROOT / "fixtures/basic_fresh.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["directives"], {"max-age": 60, "public": True})
        self.assertEqual(rep["results"][2]["decision"], "HIT")
        self.assertEqual(rep["results"][2]["status"], 200)

    def test_basic_if_none_match_304(self):
        case = json.loads((ROOT / "fixtures/basic_fresh.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["valid"])
        self.assertFalse(rep["results"][1]["proceed"])
        self.assertEqual(rep["results"][1]["status"], 304)


if __name__ == "__main__":
    unittest.main()
