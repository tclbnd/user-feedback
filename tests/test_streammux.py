"""Basic unit tests for streammux."""
import json
import unittest
from pathlib import Path

from streammux import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicStreamMuxTest(unittest.TestCase):
    def test_basic_multiplex_and_drain(self):
        case = json.loads((ROOT / "fixtures/basic_stream.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        drain = report["results"][-2]
        self.assertEqual(len(drain["drained"]), 4)
        self.assertEqual(drain["remaining_queue"], 0)

    def test_basic_snapshot(self):
        case = json.loads((ROOT / "fixtures/basic_stream.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        snap = report["results"][-1]
        self.assertEqual(snap["streams"]["r1"]["status"], "closed")
        self.assertEqual(snap["streams"]["r2"]["status"], "active")
        self.assertEqual(snap["stats"]["delivered_total"], 4)


if __name__ == "__main__":
    unittest.main()
