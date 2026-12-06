import json
from pathlib import Path
import unittest

from xpathdoc.engine import run

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads((FIXTURES / "basic_xpathdoc.json").read_text(encoding="utf-8"))

    def test_items_in_order(self):
        self.assertEqual(run(self.fixture)["results"][0],
                         {"type": "nodeset", "value": ["/0/0", "/0/1"]})

    def test_ordinal_and_text(self):
        self.assertEqual(run(self.fixture)["results"][1], {"type": "string", "value": "灯塔"})

    def test_attribute_paths(self):
        self.assertEqual(run(self.fixture)["results"][2]["value"], ["/0/0/@0", "/0/1/@0"])
