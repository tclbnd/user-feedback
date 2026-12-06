import json
import unittest
from pathlib import Path

from citecheck import evaluate_case


class BasicCiteTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_cite.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertTrue(r["all_grounded"])
        self.assertEqual(r["used_source_ids"], ["doc1"])


if __name__ == "__main__":
    unittest.main()
