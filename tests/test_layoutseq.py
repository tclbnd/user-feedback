import json
import unittest
from pathlib import Path

from layoutseq import evaluate_case


class BasicLayoutTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_layout.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertEqual(r["page_orders"]["1"], ["b1", "b2"])
        self.assertEqual(len(r["merged_blocks"]), 2)


if __name__ == "__main__":
    unittest.main()
