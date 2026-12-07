import json
import unittest
from pathlib import Path

from fractions import Fraction

from absorbmc import evaluate


class ReportTests(unittest.TestCase):
    def test_export_layout(self):
        doc = json.loads(Path("fixtures/journeys.json").read_text(encoding="utf-8"))
        report = evaluate(doc)
        self.assertEqual(len(report["transition"]), len(doc["states"]))
        self.assertEqual([item["channel"] for item in report["removals"]], doc["channels"])
        for row in report["transition"]:
            self.assertEqual(sum(map(Fraction, row)), 1)

    def test_terminal_departure_is_invalid(self):
        with self.assertRaises(ValueError):
            evaluate(dict(states=["paid", "drop"], start="paid", success="paid", drop="drop",
                          channels=[], edges=[["paid", "drop", 2]]))
