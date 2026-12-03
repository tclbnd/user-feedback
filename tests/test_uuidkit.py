"""Basic unit tests for uuidkit."""
import json
import unittest
from pathlib import Path

from uuidkit import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicUuidKitTest(unittest.TestCase):
    def test_basic_inspect_v4(self):
        case = json.loads((ROOT / "fixtures/basic_uuid.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["variant"], "rfc9562")
        self.assertEqual(r0["version"], 4)
        self.assertEqual(r0["canonical"], "f47ac10b-58cc-4372-a567-0e02b2c3d479")

    def test_basic_monotonic_v7_batch(self):
        case = json.loads((ROOT / "fixtures/basic_uuid.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["is_monotonic"])
        self.assertEqual(r2["span_ms"], 1000)


if __name__ == "__main__":
    unittest.main()
