"""Basic unit tests for mailhdr."""
import json
import unittest
from pathlib import Path

from mailhdr import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicMailHdrTest(unittest.TestCase):
    def test_basic_unfold_and_decode(self):
        case = json.loads((ROOT / "fixtures/basic_mailhdr.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertTrue(r[0]["ok"])
        self.assertEqual(r[0]["headers"][0]["value"], "Release Notice v2")
        self.assertTrue(r[1]["ok"])
        self.assertEqual(r[1]["text"], "Hello World")

    def test_basic_address_and_route(self):
        case = json.loads((ROOT / "fixtures/basic_mailhdr.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertTrue(r2["ok"])
        self.assertEqual(len(r2["mailboxes"]), 2)
        self.assertEqual(r2["mailboxes"][0]["address"], "alice@ops.example")
        r3 = report["results"][3]
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["targets"]["ops-queue"], ["alice@ops.example"])


if __name__ == "__main__":
    unittest.main()
