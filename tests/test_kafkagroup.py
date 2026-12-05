import json
import unittest
from pathlib import Path

from kafkagroup import assign_range, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicGroupTest(unittest.TestCase):
    def test_basic_fixture(self):
        rng, rr, sticky, group, lso = load("basic_kafkagroup.json")["results"]
        self.assertEqual(rng["assignment"]["c2"], [["orders", 3], ["orders", 4]])
        self.assertEqual(rr["assignment"]["c1"], [["orders", 0], ["orders", 2], ["orders", 4]])
        self.assertFalse(sticky["followup_required"])
        self.assertEqual(group["generation"], 2)
        self.assertEqual(group["committed"], [["orders", 0, 42]])
        self.assertEqual(lso["read_committed"], [0, 1, 2, 4])

    def test_range_single_topic(self):
        members = {"a": {"subscription": ["t"]}, "b": {"subscription": ["t"]}}
        out = assign_range({"t": 3}, members)
        self.assertEqual(out["a"], [("t", 0), ("t", 1)])
        self.assertEqual(out["b"], [("t", 2)])


if __name__ == "__main__":
    unittest.main()
