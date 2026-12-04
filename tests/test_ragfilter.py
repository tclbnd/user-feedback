import json
import unittest
from pathlib import Path

from ragfilter import evaluate_case


class BasicRagFilterTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_ragfilter.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["matched_ids"], ["d1"])


if __name__ == "__main__":
    unittest.main()
