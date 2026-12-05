import json
import unittest
from pathlib import Path

from slotstate import evaluate_case


class BasicSlotStateTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_slotstate.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ready"])
        self.assertEqual(r0["final_slots"]["city"]["value"], "Shanghai")
        self.assertEqual(r0["final_slots"]["guests"]["value"], 2)


if __name__ == "__main__":
    unittest.main()
