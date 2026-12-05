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


class StrictDecisionTest(unittest.TestCase):
    def test_as_set_counts_as_one_hop(self):
        res = load("strict_bgproute.json")["results"][0]
        self.assertEqual(res["best"], "set")
        self.assertEqual(res["decided_by"], "origin")
        self.assertEqual(res["ranking"], ["set", "seq2"])

    def test_med_only_compared_within_neighbor_as(self):
        res = load("strict_bgproute.json")["results"][1]
        self.assertEqual(res["best"], "a20")
        self.assertEqual(res["decided_by"], "med")
        self.assertEqual(res["ranking"], ["a20", "a50", "b10"])

    def test_router_id_compared_numerically(self):
        res = load("strict_bgproute.json")["results"][2]
        self.assertEqual(res["best"], "r9")
        self.assertEqual(res["decided_by"], "router_id")

    def test_reflection_originator_and_cluster_loop(self):
        res = load("strict_bgproute.json")["results"][3]
        self.assertEqual(res["best"], "via10")
        self.assertEqual(res["decided_by"], "router_id")
        self.assertEqual(res["ranking"], ["via10", "via9"])
        self.assertEqual(res["rejected"], [{"id": "loop", "reason": "CLUSTER_LOOP"}])

    def test_non_client_route_not_reflected_to_non_client(self):
        res = load("strict_bgproute.json")["results"][4]
        self.assertEqual(res["advertise"], False)
        self.assertEqual(res["reason"], "IBGP_NON_CLIENT")

    def test_client_route_reflected_to_non_client(self):
        res = load("strict_bgproute.json")["results"][5]
        self.assertEqual(res["advertise"], True)
        self.assertEqual(res["as_path"], [{"type": "seq", "asns": [300]}])
        self.assertEqual(res["originator_id"], "10.0.0.9")
        self.assertEqual(res["cluster_list"], ["10.0.0.1"])
