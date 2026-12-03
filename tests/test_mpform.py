"""Basic unit tests for mpform."""
import json
import unittest
from pathlib import Path

from mpform import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicMpformTest(unittest.TestCase):
    def test_basic_form_and_file_upload(self):
        case = json.loads((ROOT / "fixtures/basic_upload.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["part_count"], 2)
        self.assertEqual(r0["fields"]["title"], ["quarterly-report"])
        self.assertEqual(r0["parts"][1]["filename"], "report.txt")
        self.assertEqual(r0["parts"][1]["size"], 11)

    def test_basic_chunked_upload(self):
        case = json.loads((ROOT / "fixtures/basic_upload.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["fields"]["tag"], ["v1", "v2"])


if __name__ == "__main__":
    unittest.main()
