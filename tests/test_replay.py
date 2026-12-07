import json
import unittest
from pathlib import Path

from retenet import evaluate


class ReplayTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/basic_retenet.json"
        self.data = json.loads(path.read_text(encoding="utf-8"))

    def test_single_condition(self):
        self.assertEqual(evaluate(self.data)["fired"],
                         [{"rule": "member-offer", "facts": ["order-8"], "recency": [1]}])

    def test_working_memory_order(self):
        self.data["ops"].pop()
        result = evaluate(self.data)
        self.assertEqual(result["fired"], [])
        self.assertEqual([row["id"] for row in result["facts"]], ["order-8", "order-9"])

    def test_empty_tape(self):
        self.data["ops"].clear()
        self.assertEqual(evaluate(self.data)["stats"]["beta_tokens"], 0)


class ReteNetworkTests(unittest.TestCase):
    def test_strict_cascade_and_absence_retraction(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/strict_retenet.json"
        result = evaluate(json.loads(path.read_text(encoding="utf-8")))

        self.assertNotIn("error", result)
        self.assertEqual(
            [row["rule"] for row in result["fired"]],
            ["create-discount", "record-approval",
             "create-discount", "record-approval"],
        )
        self.assertEqual(result["fired"][0], {
            "rule": "create-discount",
            "facts": ["order-2", "vip"],
            "recency": [2, 3],
        })
        self.assertEqual(result["fired"][1], {
            "rule": "record-approval",
            "facts": ["discount-2", "order-2"],
            "recency": [5, 2],
        })
        self.assertEqual(
            [row["id"] for row in result["facts"]],
            ["discount-1", "discount-2", "order-1", "order-2", "vip"],
        )
        recency = {row["id"]: row["recency"] for row in result["facts"]}
        self.assertEqual(recency, {
            "discount-1": 7,
            "discount-2": 5,
            "order-1": 8,
            "order-2": 6,
            "vip": 3,
        })
        self.assertEqual(result["stats"]["alpha_nodes"], 5)
        self.assertEqual(result["stats"]["beta_nodes"], 5)
        self.assertEqual(result["stats"]["beta_tokens"], 2)

    def test_variable_join_and_positive_condition_order(self):
        data = {
            "rules": [{
                "id": "join",
                "when": [
                    {"kind": "order", "where": {"@id": "$order", "member": "$m"}},
                    {"kind": "benefit", "where": {"member": "$m"}},
                ],
            }],
            "ops": [
                {"op": "assert", "id": "o1", "kind": "order",
                 "attrs": {"member": "m-1"}},
                {"op": "assert", "id": "b1", "kind": "benefit",
                 "attrs": {"member": "m-1"}},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(result["fired"], [{
            "rule": "join",
            "facts": ["o1", "b1"],
            "recency": [1, 2],
        }])

    def test_negative_condition_is_covered_by_retraction(self):
        rule = {
            "id": "no-hold",
            "when": [
                {"kind": "order", "where": {"@id": "$order"}},
                {"kind": "hold", "where": {"order": "$order"}, "not": True},
            ],
        }
        data = {
            "rules": [rule],
            "ops": [
                {"op": "assert", "id": "o1", "kind": "order", "attrs": {}},
                {"op": "assert", "id": "h1", "kind": "hold",
                 "attrs": {"order": "o1"}},
                {"op": "run"},
                {"op": "retract", "id": "h1"},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(result["fired"], [{
            "rule": "no-hold", "facts": ["o1"], "recency": [1],
        }])
        self.assertEqual([f["id"] for f in result["facts"]], ["o1"])

    def test_same_version_combo_does_not_refire_but_new_version_does(self):
        rule = {"id": "gold", "when": [
            {"kind": "order", "where": {"tier": "gold"}}]}
        data = {
            "rules": [rule],
            "ops": [
                {"op": "assert", "id": "o1", "kind": "order",
                 "attrs": {"tier": "silver"}},
                {"op": "run"},
                {"op": "modify", "id": "o1", "attrs": {"tier": "gold"}},
                {"op": "run"},
                {"op": "run"},
                {"op": "modify", "id": "o1", "attrs": {"tier": "silver"}},
                {"op": "run"},
                {"op": "modify", "id": "o1", "attrs": {"tier": "gold"}},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(
            result["fired"],
            [
                {"rule": "gold", "facts": ["o1"], "recency": [2]},
                {"rule": "gold", "facts": ["o1"], "recency": [4]},
            ],
        )
        self.assertEqual(result["facts"][0]["recency"], 4)

    def test_agenda_orders_salience_then_descending_recency_then_rule_id(self):
        data = {
            "rules": [
                {"id": "a-low", "salience": 0, "when": [{"kind": "tick"}]},
                {"id": "b-high", "salience": 9, "when": [{"kind": "tick"}]},
                {"id": "z-same", "salience": 0, "when": [{"kind": "tick"}]},
            ],
            "ops": [
                {"op": "assert", "id": "t1", "kind": "tick", "attrs": {}},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(
            [row["rule"] for row in result["fired"]],
            ["b-high", "a-low", "z-same"],
        )

        newer = {
            "rules": [{"id": "only", "when": [{"kind": "tick"}]}],
            "ops": [
                {"op": "assert", "id": "old", "kind": "tick", "attrs": {}},
                {"op": "assert", "id": "new", "kind": "tick", "attrs": {}},
                {"op": "run"},
            ],
        }
        newer_result = evaluate(newer)
        self.assertEqual(
            [row["facts"][0] for row in newer_result["fired"]],
            ["new", "old"],
        )

    def test_shared_alpha_and_beta_memory(self):
        condition = {"kind": "order", "where": {"tier": "gold"}}
        data = {
            "rules": [
                {"id": "a", "when": [condition]},
                {"id": "b", "when": [dict(condition)]},
            ],
            "ops": [
                {"op": "assert", "id": "o1", "kind": "order",
                 "attrs": {"tier": "gold"}},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(result["stats"]["alpha_nodes"], 1)
        self.assertEqual(result["stats"]["alpha_items"], 1)
        self.assertEqual(result["stats"]["beta_nodes"], 1)
        self.assertEqual(result["stats"]["beta_tokens"], 1)
        self.assertEqual([row["rule"] for row in result["fired"]], ["a", "b"])

    def test_global_absence_fires_with_empty_positive_tuple(self):
        data = {
            "rules": [{
                "id": "no-hold-at-all",
                "when": [{"kind": "hold", "not": True}],
            }],
            "ops": [
                {"op": "run"},
                {"op": "assert", "id": "h1", "kind": "hold", "attrs": {}},
                {"op": "run"},
                {"op": "retract", "id": "h1"},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(result["fired"], [{
            "rule": "no-hold-at-all", "facts": [], "recency": [],
        }])
        self.assertEqual([f["id"] for f in result["facts"]], [])

    def test_bool_is_distinct_from_number(self):
        data = {
            "rules": [{"id": "flag", "when": [
                {"kind": "item", "where": {"active": True}}]}],
            "ops": [
                {"op": "assert", "id": "b", "kind": "item",
                 "attrs": {"active": True}},
                {"op": "assert", "id": "n", "kind": "item",
                 "attrs": {"active": 1}},
                {"op": "run"},
            ],
        }
        result = evaluate(data)
        self.assertEqual(result["fired"][0]["facts"], ["b"])

    def test_error_codes_are_distinct(self):
        self.assertEqual(
            evaluate({"rules": [{"id": "x", "when": []}], "ops": []}),
            {"error": {"code": "BAD_RULE"}},
        )
        self.assertEqual(
            evaluate({"rules": [], "ops": [{"op": "nope"}]}),
            {"error": {"code": "BAD_OPERATION"}},
        )
        duplicate = {
            "rules": [],
            "ops": [
                {"op": "assert", "id": "x", "kind": "k"},
                {"op": "assert", "id": "x", "kind": "k"},
            ],
        }
        self.assertEqual(
            evaluate(duplicate), {"error": {"code": "DUPLICATE_FACT"}})
        unknown = {
            "rules": [],
            "ops": [{"op": "modify", "id": "missing", "attrs": {}}],
        }
        self.assertEqual(
            evaluate(unknown), {"error": {"code": "UNKNOWN_FACT"}})

    def test_step_limit_keeps_partial_results(self):
        data = {
            "rules": [{
                "id": "loop",
                "when": [{"kind": "tick"}],
                "then": [{
                    "op": "modify", "id": "t1",
                    "attrs": {"n": 1},
                }],
            }],
            "ops": [
                {"op": "assert", "id": "t1", "kind": "tick", "attrs": {}},
                {"op": "run", "limit": 3},
            ],
        }
        result = evaluate(data)
        self.assertEqual(result["error"]["code"], "STEP_LIMIT")
        self.assertEqual(len(result["fired"]), 3)
        self.assertEqual(result["facts"][0]["recency"], 4)
        self.assertIn("stats", result)


if __name__ == "__main__":
    unittest.main()
