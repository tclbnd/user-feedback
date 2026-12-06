from decimal import Decimal
import json
from pathlib import Path
import unittest

from wandindex.engine import run

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class CatalogSearchTests(unittest.TestCase):
    def setUp(self):
        data = json.loads((FIXTURES / "basic_wandindex.json").read_text(encoding="utf-8"),
                          parse_float=Decimal)
        self.results = run(data)["results"]

    def test_weighted_ranking(self):
        self.assertEqual(self.results[3]["hits"],
                         [{"doc_id": 7, "score": "5.000000"}, {"doc_id": 12, "score": "5.000000"}])

    def test_metadata_restriction(self):
        self.assertEqual(self.results[4]["hits"],
                         [{"doc_id": 7, "score": "6.000000"}, {"doc_id": 12, "score": "2.000000"}])

    def test_successful_writes(self):
        self.assertEqual(self.results[:3], [{"op": "upsert", "error": None}] * 3)
