import json
import unittest
from pathlib import Path

from h3prio import PriorityError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicSchedulingTest(unittest.TestCase):
    def test_basic_timeline(self):
        rep = load("basic_h3prio.json")
        self.assertEqual(rep["timeline"], [4, 4, 0, 0, 0, 8, 8])
        self.assertEqual(rep["updates"], {"applied": 1, "buffered": 0, "ignored": 0})

    def test_basic_streams(self):
        rep = load("basic_h3prio.json")
        got = [(s["stream"], s["urgency"], s["incremental"], s["finished_at"]) for s in rep["streams"]]
        self.assertEqual(got, [(0, 0, False, 4), (4, 1, False, 1), (8, 3, False, 6)])

    def test_rejects_empty_events(self):
        with self.assertRaises(PriorityError):
            evaluate_case({"name": "t", "events": []})


if __name__ == "__main__":
    unittest.main()
