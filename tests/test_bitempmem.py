import json
import unittest
from pathlib import Path

from bitempmem import FactStore, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class BasicMemoryTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(json.loads((FIXTURES / "basic_bitempmem.json").read_text(encoding="utf-8")))
        res = rep["results"]
        self.assertEqual([res[1]["value"], res[3]["value"], res[4]["value"]], ["Acme", "Beta", "Acme"])
        self.assertEqual(res[3]["effective_conf"], 0.707107)
        self.assertEqual([r["value"] for r in res[5]["rows"]], ["Acme", "Beta"])

    def test_authority_beats_confidence(self):
        store = FactStore(half_life=50)
        store.assert_fact(1, "e", "a", "low", 0, None, "web", 0, 1.0)
        store.assert_fact(2, "e", "a", "high", 0, None, "registry", 2, 0.4)
        out = store.query("e", "a", 10, None)
        self.assertEqual((out["value"], out["candidates"]), ("high", 2))
