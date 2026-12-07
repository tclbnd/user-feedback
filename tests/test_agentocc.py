import json
import unittest
from pathlib import Path

from agentocc import BoardError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicBoardTest(unittest.TestCase):
    def test_basic_codes(self):
        rep = load("basic_agentocc.json")
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["OK", "LEASE_HELD", "OK", "MERGED", "VERSION_CONFLICT", "MERGED", "OK"])
        self.assertEqual(rep["results"][0]["token"], 1)

    def test_basic_final_state(self):
        rep = load("basic_agentocc.json")
        self.assertIsNone(rep["lease"])
        self.assertEqual(rep["version"], 3)
        self.assertEqual(rep["doc"], {"task": "summarize", "status": "done", "notes": ["draft"]})

    def test_unknown_op(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "operations": [{"op": "STEAL", "agent": "a", "now": 0}]})


if __name__ == "__main__":
    unittest.main()
