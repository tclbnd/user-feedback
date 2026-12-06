"""README contract conformance for fixtures/strict_entgraph.json.

The strict fixture exercises every op-error code, chained equivalence,
cross-type rejection, split/already-split, merge-id reuse, unknown entities,
the query depth cap, relationship filters, canonical min-id selection,
attribute ``(updated_at, priority, entity_id)`` ranking and edge
self-loop/duplicate accounting.
"""

import json
import unittest
from pathlib import Path

from entgraph.engine import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def strict_report():
    doc = json.loads((FIXTURES / "strict_entgraph.json").read_text(encoding="utf-8"))
    return evaluate_case(doc)


class StrictEntgraphContractTest(unittest.TestCase):
    def setUp(self):
        self.report = strict_report()
        self.entities = {e["entity_id"]: e for e in self.report["entities"]}

    def test_all_six_error_codes_are_reported_in_op_order(self):
        self.assertEqual(
            self.report["op_errors"],
            [
                {"index": 2, "code": "TYPE_CONFLICT"},
                {"index": 7, "code": "ALREADY_SPLIT"},
                {"index": 8, "code": "DUPLICATE_MERGE_ID"},
                {"index": 9, "code": "UNKNOWN_MERGE_ID"},
                {"index": 10, "code": "UNKNOWN_ENTITY"},
                {"index": 11, "code": "DEPTH_LIMIT"},
            ],
        )

    def test_final_equivalence_classes_use_minimum_id(self):
        self.assertEqual(
            [e["entity_id"] for e in self.report["entities"]],
            ["o:x", "o:z", "q:a", "q:b", "q:c", "q:e"],
        )
        self.assertEqual(self.entities["o:x"]["members"], ["o:x", "o:y"])
        self.assertEqual(self.entities["q:c"]["members"], ["q:c", "q:d"])
        # m1 was withdrawn: q:b is no longer in the q:c~q:d class.
        self.assertEqual(self.entities["q:b"]["members"], ["q:b"])
        # m3 (Person~Org) was rejected as TYPE_CONFLICT.
        self.assertEqual(self.entities["q:a"]["members"], ["q:a"])
        self.assertEqual(self.entities["q:e"]["members"], ["q:e"])
        self.assertEqual(self.entities["o:z"]["members"], ["o:z"])

    def test_attribute_winner_uses_full_rank_tuple(self):
        qc = self.entities["q:c"]["attributes"]
        self.assertEqual(
            qc["phone"],
            {"value": "555-0000", "source": "q:c", "updated_at": 300},
        )
        self.assertEqual(
            qc["city"],
            {"value": "Paris", "source": "q:d", "updated_at": 80},
        )
        self.assertEqual(
            self.entities["q:b"]["attributes"]["phone"],
            {"value": "555-0199", "source": "q:b", "updated_at": 300},
        )
        # Equal (updated_at, priority) ties broken by max entity_id -> o:y.
        self.assertEqual(
            self.entities["o:x"]["attributes"]["hq"],
            {"value": "Bonn", "source": "o:y", "updated_at": 10},
        )
        self.assertEqual(
            self.entities["q:a"]["attributes"]["city"],
            {"value": "Lyon", "source": "q:a", "updated_at": 90},
        )

    def test_final_edges_sorted_and_deduplicated(self):
        self.assertEqual(
            [(e["src"], e["rel"], e["dst"]) for e in self.report["edges"]],
            [
                ("o:x", "partner", "o:z"),
                ("o:z", "partner", "o:x"),
                ("q:a", "knows", "q:e"),
                ("q:b", "works_at", "o:x"),
                ("q:c", "knows", "q:b"),
                ("q:c", "works_at", "o:x"),
                ("q:e", "knows", "q:c"),
                ("q:e", "works_at", "o:z"),
            ],
        )
        self.assertEqual(
            self.report["stats"],
            {
                "active_merges": ["m2", "m4"],
                "self_loops_dropped": 1,   # o:x partner o:y -> o:x partner o:x
                "duplicate_edges_dropped": 1,  # q:c/q:d works_at o:x collapse
            },
        )

    def test_point_in_time_bfs_respects_depth_and_rels(self):
        queries = {q["index"]: q for q in self.report["queries"]}
        # The k=7 query is rejected with DEPTH_LIMIT, so only indices 3 and 5
        # produce query results.
        self.assertEqual(sorted(queries), [3, 5])

        first = queries[3]
        self.assertEqual(first["start"], "q:b")  # min of {q:b,q:c,q:d}
        self.assertEqual(first["k"], 3)
        self.assertEqual(
            [(n["entity_id"], n["depth"]) for n in first["nodes"]],
            [("o:x", 1), ("o:y", 1), ("o:z", 2)],
        )

        second = queries[5]
        self.assertEqual(second["start"], "q:e")
        self.assertEqual(second["k"], 2)
        # "knows" edges are filtered by the op's rels allow-list; the merged
        # o:x~o:y class is reached at depth 2 via works_at -> o:z -> partner.
        self.assertEqual(
            [(n["entity_id"], n["depth"]) for n in second["nodes"]],
            [("o:z", 1), ("o:x", 2)],
        )


if __name__ == "__main__":
    unittest.main()
