"""Basic unit tests for httpneg."""
import json
import unittest
from pathlib import Path

from httpneg import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicHttpNegTest(unittest.TestCase):
    def test_basic_negotiation_and_range(self):
        case = json.loads((ROOT / "fixtures/basic_negotiation.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["status"], 200)
        self.assertEqual(r[0]["selected"], "json_gzip_en")
        self.assertEqual(r[1]["status"], 206)
        self.assertEqual(r[1]["content_range"], "bytes 0-99/1000")

    def test_basic_dispatch(self):
        case = json.loads((ROOT / "fixtures/basic_negotiation.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertEqual(r2["status"], 206)
        self.assertEqual(r2["selected"], "text_en")
        self.assertEqual(r2["ranges"][0]["length"], 10)


if __name__ == "__main__":
    unittest.main()
