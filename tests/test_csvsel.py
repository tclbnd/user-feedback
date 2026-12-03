"""Basic unit tests for csvsel."""
import json
import unittest
from pathlib import Path

from csvsel import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCsvSelTest(unittest.TestCase):
    def test_basic_parse_and_select(self):
        case = json.loads((ROOT / "fixtures/basic_csv.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["header"], ["id", "name", "score"])
        self.assertEqual(r[0]["row_count"], 2)
        self.assertEqual(r[1]["selected_rows"], [1, 2])
        self.assertEqual(r[2]["selected_cols"], [1, 2])

    def test_basic_export_and_pipeline(self):
        case = json.loads((ROOT / "fixtures/basic_csv.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[3]["csv"], "id,name\r\n1,alice\r\n")
        self.assertEqual(r[4]["csv"], "id,name,score\r\n1,alice,95\r\n")


if __name__ == "__main__":
    unittest.main()
