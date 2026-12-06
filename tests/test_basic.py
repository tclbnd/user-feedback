import json
import unittest
from pathlib import Path

from selector import evaluate


class BasicQueries(unittest.TestCase):
    def setUp(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures" / "basic_csssel.json"
        self.rows = evaluate(json.loads(fixture.read_text()))["results"]

    def test_single_class(self):
        self.assertEqual(self.rows[0]["ids"], ["harbor"])
        self.assertEqual(self.rows[0]["specificity"], [0, 1, 1])

    def test_descendant_with_attribute(self):
        self.assertEqual(self.rows[2]["ids"], ["intro"])

    def test_preorder(self):
        self.assertEqual(self.rows[3]["ids"], ["page", "harbor", "intro", "station", "summary"])
