import json
import unittest
from pathlib import Path

from bgproute import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicDecisionTest(unittest.TestCase):
    def test_local_pref_and_rejections(self):
        res = load("basic_bgproute.json")["results"]
        self.assertEqual(res[0]["best"], "i1")
        self.assertEqual(res[0]["decided_by"], "local_pref")
        self.assertEqual(res[0]["rejected"], [{"id": "x1", "reason": "NEXT_HOP_UNREACHABLE"}, {"id": "l1", "reason": "AS_LOOP"}])

    def test_ebgp_advertisement_prepends_local_as(self):
        res = load("basic_bgproute.json")["results"]
        self.assertEqual(res[1]["as_path"], [{"type": "seq", "asns": [100, 300]}])
        self.assertEqual(res[2]["as_path"], [{"type": "seq", "asns": [65000, 200]}])
        self.assertIsNone(res[2]["originator_id"])
