import json
import unittest
from pathlib import Path

from slotroute import RouteError, crc16, evaluate_case, key_slot

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicRouteTest(unittest.TestCase):
    def test_crc16_reference_values(self):
        self.assertEqual(crc16(b"123456789"), 0x31C3)
        self.assertEqual([key_slot("foo"), key_slot("bar")], [12182, 5061])

    def test_basic_replies(self):
        rep = load("basic_slotroute.json")
        self.assertEqual([r["reply"] for r in rep["replies"]], ["OK", "OK", "OK", "MOVED", "MOVED"])
        self.assertEqual(rep["replies"][2]["slot"], 3443)
        self.assertEqual(rep["current_epoch"], 4)
        self.assertEqual(rep["nodes"][1]["slots"], [[0, 99], [5461, 10922]])

    def test_rejects_missing_ops(self):
        with self.assertRaises(RouteError):
            evaluate_case({"name": "t", "nodes": [{"id": "a" * 40, "slots": [[0, 16383]]}], "ops": []})


if __name__ == "__main__":
    unittest.main()
