import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from ragfilter import FilterSchemaError, evaluate_case, evaluate_filter, execute_filter, plan_filter

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"


def load_json_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def load_cli_module():
    spec = importlib.util.spec_from_file_location("ragfilter_check", ROOT / "ragfilter_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Existing happy-path fixture
# ---------------------------------------------------------------------------

class BasicRagFilterTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(load_json_fixture("basic_ragfilter.json"))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["matched_ids"], ["d1"])

    def test_basic_plan_shape(self):
        payload = load_json_fixture("basic_ragfilter.json")
        op = payload["operations"][0]
        result = execute_filter(op["filter"], op["capabilities"], op["documents"])
        self.assertEqual(set(result.keys()), {"plan", "candidate_ids", "matched_ids"})
        self.assertFalse(result["plan"]["short_circuit_empty"])
        self.assertIsNone(result["plan"]["residual"])
        self.assertEqual(
            result["plan"]["pushdown"],
            {
                "op": "and",
                "args": [
                    {"op": "eq", "field": "lang", "value": "zh"},
                    {"op": "gte", "field": "score", "value": 80},
                ],
            },
        )
        self.assertEqual(result["candidate_ids"], ["d1"])
        self.assertEqual(result["matched_ids"], ["d1"])


# ---------------------------------------------------------------------------
# Kleene three-valued evaluation
# ---------------------------------------------------------------------------

class ThreeValuedEvalTest(unittest.TestCase):
    def test_exists_never_unknown(self):
        self.assertEqual(evaluate_filter({"op": "exists", "field": "f"}, {}), FALSE)
        self.assertEqual(evaluate_filter({"op": "exists", "field": "f"}, {"f": None}), FALSE)
        for present in (0, "", False, [], {}):
            self.assertEqual(
                evaluate_filter({"op": "exists", "field": "f"}, {"f": present}), TRUE,
                msg=f"exists should be TRUE for {present!r}",
            )

    def test_missing_or_null_field_is_unknown_for_all_other_atoms(self):
        atoms = [
            {"op": "eq", "field": "f", "value": 1},
            {"op": "ne", "field": "f", "value": 1},
            {"op": "gt", "field": "f", "value": 1},
            {"op": "gte", "field": "f", "value": 1},
            {"op": "lt", "field": "f", "value": 1},
            {"op": "lte", "field": "f", "value": 1},
            {"op": "in", "field": "f", "values": [1, 2]},
            {"op": "regex", "field": "f", "pattern": "x"},
            {"op": "contains", "field": "f", "value": 1},
        ]
        for atom in atoms:
            self.assertEqual(evaluate_filter(atom, {}), UNKNOWN, msg=atom["op"])
            self.assertEqual(evaluate_filter(atom, {"f": None}), UNKNOWN, msg=f"null {atom['op']}")

    def test_negated_missing_field_remains_unknown_regression(self):
        # The original implementation turned a missing-field atom into FALSE and
        # then not() into TRUE, so documents lacking the field were wrongly hit by
        # negated conditions.  Kleene negation must propagate UNKNOWN.
        for atom in (
            {"op": "eq", "field": "lang", "value": "zh"},
            {"op": "ne", "field": "lang", "value": "zh"},
            {"op": "gt", "field": "score", "value": 10},
            {"op": "in", "field": "tags", "values": ["a"]},
            {"op": "regex", "field": "title", "pattern": "^RFC"},
            {"op": "contains", "field": "tags", "value": "a"},
        ):
            negated = {"op": "not", "arg": atom}
            self.assertEqual(evaluate_filter(negated, {}), UNKNOWN, msg=f"not({atom['op']}) on missing")
            self.assertEqual(
                evaluate_filter(negated, {atom["field"]: None}), UNKNOWN,
                msg=f"not({atom['op']}) on null",
            )

    def test_negation_truth_table(self):
        self.assertEqual(evaluate_filter({"op": "not", "arg": {"op": "eq", "field": "a", "value": 1}},
                                        {"a": 1}), FALSE)
        self.assertEqual(evaluate_filter({"op": "not", "arg": {"op": "eq", "field": "a", "value": 1}},
                                        {"a": 2}), TRUE)
        self.assertEqual(evaluate_filter({"op": "not", "arg": {"op": "eq", "field": "a", "value": 1}},
                                        {}), UNKNOWN)

    def test_and_or_kleene_tables(self):
        t = {"op": "eq", "field": "a", "value": 1}      # TRUE on {"a": 1}
        f = {"op": "eq", "field": "a", "value": 2}      # FALSE on {"a": 1}
        u = {"op": "eq", "field": "b", "value": 1}      # UNKNOWN (b missing)
        meta = {"a": 1}

        self.assertEqual(evaluate_filter({"op": "and", "args": [t, t]}, meta), TRUE)
        self.assertEqual(evaluate_filter({"op": "and", "args": [f, t]}, meta), FALSE)
        self.assertEqual(evaluate_filter({"op": "and", "args": [f, u]}, meta), FALSE)
        self.assertEqual(evaluate_filter({"op": "and", "args": [t, u]}, meta), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "and", "args": [u, u]}, meta), UNKNOWN)

        self.assertEqual(evaluate_filter({"op": "or", "args": [f, f]}, meta), FALSE)
        self.assertEqual(evaluate_filter({"op": "or", "args": [t, f]}, meta), TRUE)
        self.assertEqual(evaluate_filter({"op": "or", "args": [t, u]}, meta), TRUE)
        self.assertEqual(evaluate_filter({"op": "or", "args": [f, u]}, meta), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "or", "args": [u, u]}, meta), UNKNOWN)

    def test_strict_type_compatibility(self):
        # bool is only compatible with bool; int/float are mutually compatible.
        self.assertEqual(evaluate_filter({"op": "eq", "field": "f", "value": 1}, {"f": True}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "eq", "field": "f", "value": True}, {"f": True}), TRUE)
        self.assertEqual(evaluate_filter({"op": "eq", "field": "f", "value": True}, {"f": 1}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "eq", "field": "f", "value": 5}, {"f": 5.0}), TRUE)
        self.assertEqual(evaluate_filter({"op": "ne", "field": "f", "value": 5}, {"f": 5.0}), FALSE)
        self.assertEqual(evaluate_filter({"op": "eq", "field": "f", "value": "zh"}, {"f": 1}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "gt", "field": "f", "value": 10}, {"f": "20"}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "gt", "field": "f", "value": 10}, {"f": True}), UNKNOWN)

    def test_numeric_and_string_ordering(self):
        self.assertEqual(evaluate_filter({"op": "gt", "field": "s", "value": 10}, {"s": 11}), TRUE)
        self.assertEqual(evaluate_filter({"op": "gte", "field": "s", "value": 10}, {"s": 10}), TRUE)
        self.assertEqual(evaluate_filter({"op": "lt", "field": "s", "value": 10}, {"s": 9.5}), TRUE)
        self.assertEqual(evaluate_filter({"op": "lte", "field": "s", "value": 10}, {"s": 10.0}), TRUE)
        self.assertEqual(evaluate_filter({"op": "gt", "field": "t", "value": "b"}, {"t": "c"}), TRUE)
        self.assertEqual(evaluate_filter({"op": "lt", "field": "t", "value": "b"}, {"t": "a"}), TRUE)
        self.assertEqual(evaluate_filter({"op": "gte", "field": "t", "value": "b"}, {"t": "b"}), TRUE)

    def test_in_three_valued_semantics(self):
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": ["a", "b"]}, {"f": "b"}), TRUE)
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": ["a", "b"]}, {"f": "c"}), FALSE)
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": [1, 2]}, {"f": "x"}), UNKNOWN)
        # Python's True == 1 must not leak through the strict category rule.
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": [1]}, {"f": True}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": [True]}, {"f": 1}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": [True, False]}, {"f": False}), TRUE)
        self.assertEqual(evaluate_filter({"op": "in", "field": "f", "values": [1, 2]}, {}), UNKNOWN)

    def test_regex_atom(self):
        node = {"op": "regex", "field": "title", "pattern": "^RFC\\s\\d+"}
        self.assertEqual(evaluate_filter(node, {"title": "RFC 9110"}), TRUE)
        self.assertEqual(evaluate_filter(node, {"title": "notes"}), FALSE)
        self.assertEqual(evaluate_filter(node, {"title": 123}), UNKNOWN)
        self.assertEqual(evaluate_filter(node, {"title": None}), UNKNOWN)
        self.assertEqual(evaluate_filter(node, {}), UNKNOWN)
        with self.assertRaises(FilterSchemaError):
            evaluate_filter({"op": "regex", "field": "title", "pattern": "["}, {"title": "x"})

    def test_contains_atom(self):
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": "x"},
                                        {"tags": ["a", "x"]}), TRUE)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": "x"},
                                        {"tags": ["a"]}), FALSE)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": 2},
                                        {"tags": [1, 2]}), TRUE)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": 1},
                                        {"tags": [True]}), FALSE)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": True},
                                        {"tags": [1]}), FALSE)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": "x"},
                                        {"tags": "ax"}), UNKNOWN)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": "x"},
                                        {"tags": []}), FALSE)
        self.assertEqual(evaluate_filter({"op": "contains", "field": "tags", "value": "x"}, {}), UNKNOWN)

    def test_only_true_documents_are_kept_under_negation(self):
        # End-to-end regression for the missing-field/negation mis-hit.
        flt = {"op": "not", "arg": {"op": "eq", "field": "lang", "value": "zh"}}
        docs = [
            {"id": "missing-lang", "meta": {}},
            {"id": "zh-doc", "meta": {"lang": "zh"}},
            {"id": "en-doc", "meta": {"lang": "en"}},
        ]
        out = execute_filter(flt, {"indexed_fields": []}, docs)
        self.assertEqual(out["matched_ids"], ["en-doc"])
        self.assertEqual(out["candidate_ids"], ["missing-lang", "zh-doc", "en-doc"])

        flt_ne = {"op": "ne", "field": "lang", "value": "zh"}
        out_ne = execute_filter(flt_ne, {"indexed_fields": ["lang"]}, docs)
        self.assertEqual(out_ne["matched_ids"], ["en-doc"])


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

class SchemaValidationTest(unittest.TestCase):
    def assertRaisesSchema(self, fn, label):
        with self.assertRaises(FilterSchemaError, msg=label):
            fn()

    def test_invalid_field_names(self):
        for field in ("", "a b", "a\tb", "a\nb", 123, None):
            self.assertRaisesSchema(
                lambda f=field: evaluate_filter({"op": "eq", "field": f, "value": 1}, {}),
                f"field={field!r}",
            )

    def test_invalid_scalar_values(self):
        bad_values = [None, [1], {"a": 1}, float("nan"), float("inf"), float("-inf")]
        for value in bad_values:
            self.assertRaisesSchema(
                lambda v=value: evaluate_filter({"op": "eq", "field": "f", "value": v}, {}),
                f"eq value={value!r}",
            )
            self.assertRaisesSchema(
                lambda v=value: evaluate_filter({"op": "contains", "field": "f", "value": v}, {}),
                f"contains value={value!r}",
            )

    def test_ordering_rejects_bool_and_containers(self):
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "gt", "field": "f", "value": True}, {}), "bool gt")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "gte", "field": "f", "value": False}, {}), "bool gte")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "lt", "field": "f", "value": None}, {}), "none lt")
        # Strings and finite numbers are legal ordering values.
        evaluate_filter({"op": "gt", "field": "f", "value": "a"}, {"f": "b"})
        evaluate_filter({"op": "lte", "field": "f", "value": 1.5}, {"f": 1.5})

    def test_in_list_grammar(self):
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "in", "field": "f", "values": []}, {}), "empty")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "in", "field": "f", "values": [1, None]}, {}), "null item")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "in", "field": "f", "values": [float("nan")]}, {}), "nan item")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "in", "field": "f"}, {}), "missing values")
        evaluate_filter({"op": "in", "field": "f", "values": ["a", 1, True, 2.5]}, {"f": "a"})

    def test_regex_validation(self):
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "regex", "field": "f", "pattern": "("}, {}), "bad pattern")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "regex", "field": "f", "pattern": 123}, {}), "non-str pattern")
        evaluate_filter({"op": "regex", "field": "f", "pattern": ""}, {"f": "x"})

    def test_exists_exact_keys(self):
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "exists", "field": "f", "extra": 1}, {}), "extra key")
        self.assertRaisesSchema(
            lambda: evaluate_filter({"op": "exists"}, {}), "missing field")

    def test_logical_node_grammar(self):
        self.assertRaisesSchema(lambda: evaluate_filter({"op": "and", "args": []}, {}), "empty and")
        self.assertRaisesSchema(lambda: evaluate_filter({"op": "or", "args": []}, {}), "empty or")
        self.assertRaisesSchema(lambda: evaluate_filter({"op": "and", "args": "x"}, {}), "args not list")
        self.assertRaisesSchema(lambda: evaluate_filter({"op": "not"}, {}), "not without arg")
        self.assertRaisesSchema(lambda: evaluate_filter({"op": "bogus", "field": "f"}, {}), "unknown op")
        self.assertRaisesSchema(lambda: evaluate_filter("not-a-dict", {}), "node not dict")

    def test_capabilities_schema(self):
        flt = {"op": "eq", "field": "f", "value": 1}
        self.assertRaisesSchema(lambda: plan_filter(flt, None), "caps None")
        self.assertRaisesSchema(lambda: plan_filter(flt, {"indexed_fields": "f"}), "indexed str")
        self.assertRaisesSchema(lambda: plan_filter(flt, {"indexed_fields": [""]}), "empty field")
        self.assertRaisesSchema(lambda: plan_filter(flt, {"supported_ops": ["eq", "nope"]}), "bad op")
        self.assertRaisesSchema(lambda: plan_filter(flt, {"supported_ops": "eq"}), "supported str")
        plan_filter(flt, {"indexed_fields": [], "supported_ops": []})

    def test_documents_schema(self):
        flt = {"op": "exists", "field": "f"}
        caps = {"indexed_fields": ["f"]}
        self.assertRaisesSchema(lambda: execute_filter(flt, caps, {}), "docs not list")
        self.assertRaisesSchema(
            lambda: execute_filter(flt, caps, [{"meta": {}}]), "missing id")
        self.assertRaisesSchema(
            lambda: execute_filter(flt, caps, [{"id": "a", "meta": []}]), "meta not dict")
        self.assertRaisesSchema(
            lambda: execute_filter(flt, caps, [{"id": "a", "meta": {}}, {"id": "a", "meta": {}}]),
            "duplicate id")

    def test_case_payload_schema(self):
        self.assertRaisesSchema(lambda: evaluate_case({"name": "  ", "operations": []}), "bad name")
        self.assertRaisesSchema(lambda: evaluate_case({"name": "x", "operations": []}), "empty ops")
        self.assertRaisesSchema(
            lambda: evaluate_case({"name": "x", "operations": [{"op": "nope"}]}), "bad op")
        self.assertRaisesSchema(
            lambda: evaluate_case({"name": "x", "operations": [{"op": "eval"}]}), "eval missing keys")


# ---------------------------------------------------------------------------
# De Morgan push-down and canonicalisation
# ---------------------------------------------------------------------------

class DeMorganNormalisationTest(unittest.TestCase):
    ALL_CAPS = {
        "indexed_fields": ["a", "b", "c", "f", "x", "y", "g", "t", "title", "tags"],
        "supported_ops": ["eq", "ne", "gt", "gte", "lt", "lte", "in", "exists", "regex", "contains"],
    }

    def plan_of(self, flt, caps=None):
        return plan_filter(flt, caps if caps is not None else self.ALL_CAPS)

    def test_leaf_negation_reversal_table(self):
        cases = [
            ({"op": "eq", "field": "a", "value": 1}, {"op": "ne", "field": "a", "value": 1}),
            ({"op": "ne", "field": "a", "value": 1}, {"op": "eq", "field": "a", "value": 1}),
            ({"op": "gt", "field": "a", "value": 10}, {"op": "lte", "field": "a", "value": 10}),
            ({"op": "gte", "field": "a", "value": 10}, {"op": "lt", "field": "a", "value": 10}),
            ({"op": "lt", "field": "a", "value": 10}, {"op": "gte", "field": "a", "value": 10}),
            ({"op": "lte", "field": "a", "value": 10}, {"op": "gt", "field": "a", "value": 10}),
        ]
        for atom, reversed_atom in cases:
            plan = self.plan_of({"op": "not", "arg": atom})
            self.assertFalse(plan["short_circuit_empty"])
            self.assertIsNone(plan["residual"])
            self.assertEqual(plan["pushdown"], reversed_atom, msg=atom["op"])

    def test_double_negation_eliminated(self):
        plan = self.plan_of({"op": "not", "arg": {"op": "not", "arg": {"op": "eq", "field": "a", "value": 1}}})
        self.assertEqual(plan["pushdown"], {"op": "eq", "field": "a", "value": 1})

    def test_de_morgan_and_becomes_or(self):
        flt = {"op": "not", "arg": {"op": "and", "args": [
            {"op": "eq", "field": "a", "value": 1},
            {"op": "gt", "field": "b", "value": 2},
        ]}}
        plan = self.plan_of(flt)
        self.assertIsNone(plan["residual"])
        self.assertEqual(plan["pushdown"], {
            "op": "or",
            "args": [
                {"op": "ne", "field": "a", "value": 1},
                {"op": "lte", "field": "b", "value": 2},
            ],
        })

    def test_de_morgan_or_becomes_and(self):
        flt = {"op": "not", "arg": {"op": "or", "args": [
            {"op": "eq", "field": "a", "value": 1},
            {"op": "gt", "field": "b", "value": 2},
        ]}}
        plan = self.plan_of(flt)
        self.assertEqual(plan["pushdown"], {
            "op": "and",
            "args": [
                {"op": "ne", "field": "a", "value": 1},
                {"op": "lte", "field": "b", "value": 2},
            ],
        })

    def test_unreversible_negations_keep_not_wrapper(self):
        for atom in (
            {"op": "exists", "field": "f"},
            {"op": "in", "field": "f", "values": ["a"]},
            {"op": "regex", "field": "title", "pattern": "^R"},
            {"op": "contains", "field": "tags", "value": "a"},
        ):
            plan = self.plan_of({"op": "not", "arg": atom})
            self.assertEqual(plan["pushdown"], {"op": "not", "arg": atom})

    def test_nested_and_flattened_sorted_and_deduped(self):
        flt = {"op": "and", "args": [
            {"op": "and", "args": [
                {"op": "eq", "field": "b", "value": 2},
                {"op": "eq", "field": "a", "value": 1},
            ]},
            {"op": "eq", "field": "c", "value": 3},
            {"op": "eq", "field": "a", "value": 1},
        ]}
        plan = self.plan_of(flt)
        self.assertEqual(plan["pushdown"], {
            "op": "and",
            "args": [
                {"op": "eq", "field": "a", "value": 1},
                {"op": "eq", "field": "b", "value": 2},
                {"op": "eq", "field": "c", "value": 3},
            ],
        })

    def test_single_surviving_arg_unwraps_and(self):
        plan = self.plan_of({"op": "and", "args": [
            {"op": "eq", "field": "a", "value": 1},
            {"op": "eq", "field": "a", "value": 1},
        ]})
        self.assertEqual(plan["pushdown"], {"op": "eq", "field": "a", "value": 1})


# ---------------------------------------------------------------------------
# Interval folding and contradiction short-circuit
# ---------------------------------------------------------------------------

class IntervalFoldingTest(unittest.TestCase):
    CAPS = {"indexed_fields": ["x", "f", "score"]}

    def plan(self, flt):
        return plan_filter(flt, self.CAPS)

    def test_overlapping_lower_bounds_tighten(self):
        plan = self.plan({"op": "and", "args": [
            {"op": "gte", "field": "x", "value": 10},
            {"op": "gt", "field": "x", "value": 5},
        ]})
        self.assertFalse(plan["short_circuit_empty"])
        self.assertEqual(plan["pushdown"], {"op": "gte", "field": "x", "value": 10})
        self.assertIsNone(plan["residual"])

    def test_keeps_tightened_lower_and_upper(self):
        plan = self.plan({"op": "and", "args": [
            {"op": "gte", "field": "score", "value": 10},
            {"op": "gt", "field": "score", "value": 5},
            {"op": "lte", "field": "score", "value": 20},
        ]})
        self.assertEqual(plan["pushdown"], {
            "op": "and",
            "args": [
                {"op": "gte", "field": "score", "value": 10},
                {"op": "lte", "field": "score", "value": 20},
            ],
        })

    def test_lone_one_sided_bounds_are_not_dropped(self):
        # Regression for a folding rebuild bug: a lone gte/lt has no opposite
        # bound but must still be emitted (and must not be consumed away).
        plan = self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": "zh"},
            {"op": "gte", "field": "score", "value": 80},
        ]})
        self.assertFalse(plan["short_circuit_empty"])
        self.assertEqual(plan["pushdown"], {
            "op": "and",
            "args": [
                {"op": "eq", "field": "f", "value": "zh"},
                {"op": "gte", "field": "score", "value": 80},
            ],
        })

        plan_upper = self.plan({"op": "and", "args": [
            {"op": "lt", "field": "score", "value": 100},
            {"op": "eq", "field": "f", "value": "zh"},
        ]})
        self.assertEqual(plan_upper["pushdown"], {
            "op": "and",
            "args": [
                {"op": "eq", "field": "f", "value": "zh"},
                {"op": "lt", "field": "score", "value": 100},
            ],
        })

    def test_closed_point_folds_to_eq(self):
        plan = self.plan({"op": "and", "args": [
            {"op": "gte", "field": "x", "value": 10},
            {"op": "lte", "field": "x", "value": 10},
        ]})
        self.assertEqual(plan["pushdown"], {"op": "eq", "field": "x", "value": 10})

    def test_strict_boundary_at_same_point_is_unsatisfiable(self):
        for flt in (
            {"op": "and", "args": [
                {"op": "gt", "field": "x", "value": 10},
                {"op": "lte", "field": "x", "value": 10},
            ]},
            {"op": "and", "args": [
                {"op": "gte", "field": "x", "value": 10},
                {"op": "lt", "field": "x", "value": 10},
            ]},
            {"op": "and", "args": [
                {"op": "gt", "field": "x", "value": 10},
                {"op": "lt", "field": "x", "value": 10},
            ]},
        ):
            plan = self.plan(flt)
            self.assertEqual(plan, {"short_circuit_empty": True, "pushdown": None, "residual": None})

    def test_disjoint_ranges_unsatisfiable(self):
        plan = self.plan({"op": "and", "args": [
            {"op": "gt", "field": "x", "value": 20},
            {"op": "lte", "field": "x", "value": 10},
        ]})
        self.assertTrue(plan["short_circuit_empty"])

    def test_equality_conflicts(self):
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "x", "value": 5},
            {"op": "eq", "field": "x", "value": 6},
        ]})["short_circuit_empty"])
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": "a"},
            {"op": "eq", "field": "f", "value": "b"},
        ]})["short_circuit_empty"])
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": True},
            {"op": "eq", "field": "f", "value": False},
        ]})["short_circuit_empty"])
        # Type-incompatible equalities.
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": "zh"},
            {"op": "eq", "field": "f", "value": 1},
        ]})["short_circuit_empty"])

    def test_eq_against_incompatible_interval_is_unsat(self):
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": "zh"},
            {"op": "gt", "field": "f", "value": 10},
        ]})["short_circuit_empty"])
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": True},
            {"op": "gte", "field": "f", "value": 1},
        ]})["short_circuit_empty"])
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": 1},
            {"op": "gt", "field": "f", "value": "a"},
        ]})["short_circuit_empty"])

    def test_eq_ne_contradiction_and_retention(self):
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": "a"},
            {"op": "ne", "field": "f", "value": "a"},
        ]})["short_circuit_empty"])
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": 1},
            {"op": "ne", "field": "f", "value": 1.0},
        ]})["short_circuit_empty"])

        plan = self.plan({"op": "and", "args": [
            {"op": "eq", "field": "f", "value": "a"},
            {"op": "ne", "field": "f", "value": "b"},
        ]})
        self.assertFalse(plan["short_circuit_empty"])
        ops = [n["op"] for n in plan["pushdown"]["args"]]
        self.assertEqual(sorted(ops), ["eq", "ne"])

    def test_exists_contradictions(self):
        self.assertTrue(self.plan({"op": "and", "args": [
            {"op": "exists", "field": "f"},
            {"op": "not", "arg": {"op": "exists", "field": "f"}},
        ]})["short_circuit_empty"])

        positive_atoms = [
            {"op": "eq", "field": "f", "value": 1},
            {"op": "ne", "field": "f", "value": 1},
            {"op": "gt", "field": "f", "value": 1},
            {"op": "gte", "field": "f", "value": 1},
            {"op": "lt", "field": "f", "value": 1},
            {"op": "lte", "field": "f", "value": 1},
            {"op": "in", "field": "f", "values": [1]},
            {"op": "regex", "field": "f", "pattern": "x"},
            {"op": "contains", "field": "f", "value": 1},
            {"op": "not", "arg": {"op": "in", "field": "f", "values": [1]}},
            {"op": "not", "arg": {"op": "regex", "field": "f", "pattern": "x"}},
            {"op": "not", "arg": {"op": "contains", "field": "f", "value": 1}},
        ]
        for atom in positive_atoms:
            plan = self.plan({"op": "and", "args": [
                {"op": "not", "arg": {"op": "exists", "field": "f"}}, atom,
            ]})
            self.assertTrue(plan["short_circuit_empty"], msg=f"not-exists + {atom['op']}")

    def test_not_exists_with_or_alternative_branch_is_not_unsat(self):
        # The or subtree may be TRUE through a branch on another field, so the
        # not-exists rule must not reach inside composite children.
        flt = {"op": "and", "args": [
            {"op": "not", "arg": {"op": "exists", "field": "f"}},
            {"op": "or", "args": [
                {"op": "eq", "field": "f", "value": 1},
                {"op": "eq", "field": "g", "value": 2},
            ]},
        ]}
        caps = {"indexed_fields": ["f", "g"]}
        plan = plan_filter(flt, caps)
        self.assertFalse(plan["short_circuit_empty"])
        out = execute_filter(flt, caps, [
            {"id": "rescued-by-g", "meta": {"g": 2}},
            {"id": "f-present", "meta": {"f": 1, "g": 2}},
            {"id": "nothing", "meta": {}},
        ])
        self.assertEqual(out["matched_ids"], ["rescued-by-g"])

    def test_or_drops_unsat_branches_and_unwraps(self):
        flt = {"op": "or", "args": [
            {"op": "and", "args": [
                {"op": "gt", "field": "x", "value": 10},
                {"op": "lte", "field": "x", "value": 10},
            ]},
            {"op": "eq", "field": "y", "value": 1},
        ]}
        plan = plan_filter(flt, {"indexed_fields": ["y"]})
        self.assertFalse(plan["short_circuit_empty"])
        self.assertEqual(plan["pushdown"], {"op": "eq", "field": "y", "value": 1})
        self.assertIsNone(plan["residual"])

    def test_or_all_branches_unsat_short_circuits(self):
        flt = {"op": "or", "args": [
            {"op": "and", "args": [
                {"op": "gt", "field": "x", "value": 10},
                {"op": "lte", "field": "x", "value": 10},
            ]},
            {"op": "and", "args": [
                {"op": "eq", "field": "y", "value": 1},
                {"op": "ne", "field": "y", "value": 1},
            ]},
        ]}
        plan = plan_filter(flt, {"indexed_fields": ["x", "y"]})
        self.assertEqual(plan, {"short_circuit_empty": True, "pushdown": None, "residual": None})

    def test_short_circuit_execute_returns_empty_without_candidates(self):
        flt = {"op": "and", "args": [
            {"op": "gt", "field": "score", "value": 10},
            {"op": "lte", "field": "score", "value": 10},
        ]}
        docs = [{"id": "d1", "meta": {"score": 10}}, {"id": "d2", "meta": {"score": 11}}]
        out = execute_filter(flt, {"indexed_fields": ["score"]}, docs)
        self.assertEqual(out["candidate_ids"], [])
        self.assertEqual(out["matched_ids"], [])
        self.assertTrue(out["plan"]["short_circuit_empty"])


# ---------------------------------------------------------------------------
# Safe pushdown / residual splitting
# ---------------------------------------------------------------------------

class PushdownSplitTest(unittest.TestCase):
    def test_or_with_non_pushable_branch_stays_whole_in_residual(self):
        # The exact bug #3: an indexable sub-condition inside an or must not be
        # yanked out as a pre-filter.
        flt = {"op": "or", "args": [
            {"op": "eq", "field": "lang", "value": "zh"},
            {"op": "regex", "field": "title", "pattern": "^RFC"},
        ]}
        caps = {"indexed_fields": ["lang"]}  # regex is not in default supported ops
        plan = plan_filter(flt, caps)
        self.assertFalse(plan["short_circuit_empty"])
        self.assertIsNone(plan["pushdown"])
        self.assertEqual(plan["residual"], flt)

        out = execute_filter(flt, caps, [
            {"id": "zh", "meta": {"lang": "zh", "title": "notes"}},
            {"id": "rfc", "meta": {"lang": "en", "title": "RFC 9110"}},
            {"id": "neither", "meta": {"lang": "en", "title": "notes"}},
        ])
        self.assertEqual(out["candidate_ids"], ["zh", "rfc", "neither"])
        self.assertEqual(out["matched_ids"], ["zh", "rfc"])

    def test_top_and_splits_push_and_residual_single_items(self):
        flt = {"op": "and", "args": [
            {"op": "eq", "field": "lang", "value": "zh"},
            {"op": "regex", "field": "title", "pattern": "^RFC"},
        ]}
        plan = plan_filter(flt, {"indexed_fields": ["lang"]})
        self.assertEqual(plan["pushdown"], {"op": "eq", "field": "lang", "value": "zh"})
        self.assertEqual(plan["residual"], {"op": "regex", "field": "title", "pattern": "^RFC"})

    def test_residual_wrapped_as_and_when_multiple(self):
        flt = {"op": "and", "args": [
            {"op": "regex", "field": "title", "pattern": "a"},
            {"op": "contains", "field": "tags", "value": "x"},
        ]}
        plan = plan_filter(flt, {"indexed_fields": []})
        self.assertIsNone(plan["pushdown"])
        self.assertEqual(plan["residual"], {"op": "and", "args": [
            {"op": "contains", "field": "tags", "value": "x"},
            {"op": "regex", "field": "title", "pattern": "a"},
        ]})

    def test_all_pushable_has_no_residual(self):
        flt = {"op": "and", "args": [
            {"op": "eq", "field": "lang", "value": "zh"},
            {"op": "gte", "field": "score", "value": 80},
        ]}
        plan = plan_filter(flt, {"indexed_fields": ["lang", "score"]})
        self.assertIsNone(plan["residual"])
        self.assertEqual(plan["pushdown"]["op"], "and")

    def test_supported_ops_subset_is_honoured(self):
        flt = {"op": "and", "args": [
            {"op": "eq", "field": "a", "value": 1},
            {"op": "gt", "field": "b", "value": 2},
        ]}
        plan = plan_filter(flt, {"indexed_fields": ["a"], "supported_ops": ["eq"]})
        self.assertFalse(plan["short_circuit_empty"])
        self.assertEqual(plan["pushdown"], {"op": "eq", "field": "a", "value": 1})
        self.assertEqual(plan["residual"], {"op": "gt", "field": "b", "value": 2})

    def test_not_node_pushability_follows_child(self):
        flt = {"op": "not", "arg": {"op": "exists", "field": "f"}}
        plan = plan_filter(flt, {"indexed_fields": ["f"]})
        self.assertEqual(plan["pushdown"], flt)
        out = execute_filter(flt, {"indexed_fields": ["f"]}, [
            {"id": "has", "meta": {"f": 1}},
            {"id": "missing", "meta": {}},
        ])
        self.assertEqual(out["matched_ids"], ["missing"])

    def test_regex_pushable_when_explicitly_supported_and_indexed(self):
        flt = {"op": "regex", "field": "title", "pattern": "^RFC"}
        plan = plan_filter(flt, {"indexed_fields": ["title"], "supported_ops": ["regex"]})
        self.assertEqual(plan["pushdown"], flt)
        self.assertIsNone(plan["residual"])

    def test_plan_dict_has_exactly_contract_keys(self):
        plan = plan_filter({"op": "eq", "field": "f", "value": 1}, {"indexed_fields": ["f"]})
        self.assertEqual(set(plan.keys()), {"short_circuit_empty", "pushdown", "residual"})


# ---------------------------------------------------------------------------
# The strict reproduction fixture (the three reported defects together)
# ---------------------------------------------------------------------------

class StrictFixtureIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = load_json_fixture("strict_ragfilter.json")
        cls.rep = evaluate_case(cls.payload)

    def test_case_valid(self):
        self.assertTrue(self.rep["valid"], msg=self.rep.get("error"))
        self.assertIsNone(self.rep["error"])
        self.assertEqual(len(self.rep["results"]), 2)

    def test_first_operation_plan_folds_ranges_and_keeps_or_whole(self):
        result = self.rep["results"][0]
        self.assertEqual(result["op"], "execute")
        self.assertEqual(result["plan"], {
            "short_circuit_empty": False,
            "pushdown": {
                "op": "and",
                "args": [
                    {"op": "gte", "field": "score", "value": 10},
                    {"op": "lte", "field": "score", "value": 20},
                ],
            },
            "residual": {
                "op": "or",
                "args": [
                    {"op": "eq", "field": "lang", "value": "zh"},
                    {"op": "regex", "field": "title", "pattern": "^RFC"},
                ],
            },
        })

    def test_first_operation_candidates_and_matches(self):
        result = self.rep["results"][0]
        # d2 (lang=en, title=RFC 9110) must survive the pushdown stage and be
        # matched by the regex branch of the residual or; d3 lacks score and is
        # excluded by the UNKNOWN range predicates; d4 exceeds the folded upper.
        self.assertEqual(result["candidate_ids"], ["d1", "d2"])
        self.assertEqual(result["matched_ids"], ["d1", "d2"])

    def test_second_operation_contradiction_short_circuits(self):
        result = self.rep["results"][1]
        self.assertEqual(result["plan"], {
            "short_circuit_empty": True,
            "pushdown": None,
            "residual": None,
        })
        self.assertEqual(result["candidate_ids"], [])
        self.assertEqual(result["matched_ids"], [])


# ---------------------------------------------------------------------------
# Case operation dispatch (eval / plan)
# ---------------------------------------------------------------------------

class CaseOperationDispatchTest(unittest.TestCase):
    def test_eval_operation_returns_three_valued_result(self):
        payload = {"name": "eval-dispatch", "operations": [
            {"op": "eval",
             "filter": {"op": "not", "arg": {"op": "eq", "field": "lang", "value": "zh"}},
             "meta": {}},
            {"op": "eval",
             "filter": {"op": "eq", "field": "lang", "value": "zh"},
             "meta": {"lang": "zh"}},
        ]}
        rep = evaluate_case(payload)
        self.assertTrue(rep["valid"])
        self.assertEqual([r["result"] for r in rep["results"]], [UNKNOWN, TRUE])
        self.assertEqual(rep["results"][0]["op"], "eval")

    def test_plan_operation_returns_plan(self):
        payload = {"name": "plan-dispatch", "operations": [
            {"op": "plan",
             "filter": {"op": "and", "args": [
                 {"op": "gt", "field": "score", "value": 10},
                 {"op": "lte", "field": "score", "value": 10},
             ]},
             "capabilities": {"indexed_fields": ["score"]}},
        ]}
        rep = evaluate_case(payload)
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["op"], "plan")
        self.assertTrue(rep["results"][0]["plan"]["short_circuit_empty"])


# ---------------------------------------------------------------------------
# CLI entrypoint behaviour
# ---------------------------------------------------------------------------

class CliEntrypointTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cli = load_cli_module()

    def _run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_no_args_prints_usage_and_returns_2(self):
        rc, out, err = self._run_cli([])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("usage", err)

    def test_basic_fixture_exit_0_and_json_report(self):
        rc, out, _ = self._run_cli([str(FIXTURES / "basic_ragfilter.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(out)
        self.assertEqual(reports[0]["file"], "basic_ragfilter.json")
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["results"][0]["matched_ids"], ["d1"])

    def test_strict_fixture_exit_0_with_corrected_results(self):
        rc, out, _ = self._run_cli([str(FIXTURES / "strict_ragfilter.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(out)
        self.assertTrue(all(r["valid"] for r in reports))
        first = reports[0]["results"][0]
        self.assertEqual(first["matched_ids"], ["d1", "d2"])
        self.assertEqual(reports[0]["results"][1]["plan"]["short_circuit_empty"], True)

    def test_invalid_json_file_returns_1_with_error_report(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("{this is not valid json")
            rc, out, _ = self._run_cli([path])
            self.assertEqual(rc, 1)
            report = json.loads(out)[0]
            self.assertFalse(report["valid"])
            self.assertIsNotNone(report["error"])
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
