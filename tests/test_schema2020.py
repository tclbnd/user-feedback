"""Unit tests for the JSON Schema Draft 2020-12 validator (schema2020)."""
import json
import unittest
from pathlib import Path

from schema2020 import SchemaError, evaluate_case, validate_instance
from schema2020.validator import json_equal

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def case(schema, instances, registry=None, name="unit"):
    return {"name": name, "schema": schema,
            "registry": registry,
            "instances": [{"id": "c%d" % i, "data": d} for i, d in enumerate(instances)]}


def validity(schema, value, registry=None):
    return validate_instance(schema, value, registry=registry)["valid"]


class FixtureTest(unittest.TestCase):
    def test_basic_tool_call_fixture(self):
        doc = json.loads((FIXTURES / "basic_tool_call.json").read_text(encoding="utf-8"))
        rep = evaluate_case(doc)
        self.assertTrue(rep["schema_valid"])
        self.assertEqual(rep["total"], 2)
        self.assertEqual(rep["valid_count"], 1)
        self.assertTrue(rep["results"][0]["valid"])
        self.assertEqual(rep["results"][0]["evaluated_properties"], ["retries", "tool"])
        self.assertFalse(rep["results"][1]["valid"])
        self.assertIsNotNone(rep["results"][1]["error"])

    def test_structured_agent_fixture_outcomes(self):
        doc = json.loads((FIXTURES / "structured_agent_2020.json").read_text(encoding="utf-8"))
        rep = evaluate_case(doc)
        self.assertTrue(rep["schema_valid"], rep.get("error"))
        by_id = {r["id"]: r for r in rep["results"]}
        self.assertEqual(rep["valid_count"], 1)
        self.assertTrue(by_id["valid_tree"]["valid"])
        for bad in ("bool_not_int", "child_extra_prop_via_dynamicRef",
                    "failed_anyof_branch_prop_not_evaluated", "unique_1_vs_1_point_0"):
            self.assertFalse(by_id[bad]["valid"], bad)
            self.assertIsNotNone(by_id[bad]["error"])
        # Whole-float 2.0 is still an integer; annotations reach the top level.
        self.assertEqual(by_id["valid_tree"]["evaluated_properties"],
                         ["children", "kind", "priority", "steps"])


class StrictTypeTest(unittest.TestCase):
    def test_booleans_are_not_integers_or_numbers(self):
        self.assertFalse(validity({"type": "integer"}, True))
        self.assertFalse(validity({"type": "number"}, False))
        self.assertTrue(validity({"type": "boolean"}, True))

    def test_whole_floats_are_integers(self):
        self.assertTrue(validity({"type": "integer"}, 2.0))
        self.assertFalse(validity({"type": "integer"}, 2.5))
        self.assertTrue(validity({"type": "number"}, 2.5))

    def test_numeric_keywords_ignore_booleans(self):
        schema = {"type": "integer", "minimum": 1, "maximum": 5}
        self.assertFalse(validity(schema, True))
        self.assertTrue(validity(schema, 3))
        self.assertFalse(validity(schema, 0))

    def test_other_types(self):
        self.assertTrue(validity({"type": "null"}, None))
        self.assertTrue(validity({"type": ["string", "null"]}, None))
        self.assertTrue(validity({"type": ["string", "null"]}, "x"))
        self.assertFalse(validity({"type": ["string", "null"]}, 1))


class StrictEqualityTest(unittest.TestCase):
    def test_json_equal_semantics(self):
        self.assertTrue(json_equal(1, 1.0))
        self.assertFalse(json_equal(True, 1))
        self.assertFalse(json_equal(False, 0))
        self.assertTrue(json_equal({"a": [1, 2]}, {"a": [1.0, 2]}))
        self.assertFalse(json_equal({"a": 1}, {"a": True}))
        self.assertTrue(json_equal([1, {"b": 2}], [1.0, {"b": 2.0}]))
        self.assertFalse(json_equal([1, 2], [2, 1]))

    def test_unique_items_strict(self):
        schema = {"type": "array", "uniqueItems": True}
        self.assertFalse(validity(schema, [1, 1.0]))
        self.assertTrue(validity(schema, [1, 2]))
        self.assertTrue(validity(schema, [True, 1]))  # distinct JSON values
        self.assertTrue(validity(schema, [False, 0]))

    def test_enum_and_const_equality(self):
        self.assertTrue(validity({"enum": [1, "two"]}, 1.0))
        self.assertFalse(validity({"enum": [1]}, True))
        self.assertTrue(validity({"const": {"k": 1}}, {"k": 1.0}))
        self.assertFalse(validity({"const": {"k": 1}}, {"k": True}))


class RefSiblingTest(unittest.TestCase):
    def test_ref_keeps_sibling_keywords(self):
        schema = {
            "$defs": {"name": {"type": "string", "minLength": 3}},
            "type": "object",
            "properties": {
                "name": {"$ref": "#/$defs/name", "maxLength": 5}
            },
        }
        self.assertTrue(validity(schema, {"name": "abcd"}))
        self.assertFalse(validity(schema, {"name": "ab"}))      # minLength from $ref
        self.assertFalse(validity(schema, {"name": "abcdef"}))  # sibling maxLength

    def test_pointer_ref_with_escapes(self):
        schema = {"$defs": {"a/b": {"type": "integer"}},
                 "properties": {"x": {"$ref": "#/$defs/a~1b"}}}
        self.assertTrue(validity(schema, {"x": 1}))
        self.assertFalse(validity(schema, {"x": "1"}))

    def test_unresolvable_ref_is_schema_error(self):
        rep = evaluate_case(case({"$ref": "#/$defs/missing"}, [1]))
        self.assertFalse(rep["schema_valid"])


class DynamicRefTest(unittest.TestCase):
    def _tree_schemas(self):
        registry = {
            "https://x/base": {
                "$id": "https://x/base",
                "$dynamicAnchor": "node",
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "children": {"type": "array",
                                 "items": {"$dynamicRef": "#node"}},
                },
            }
        }
        root = {
            "$id": "https://x/strict",
            "$dynamicAnchor": "node",
            "$ref": "https://x/base",
            "properties": {"kind": {"enum": ["a", "b"]}},
            "unevaluatedProperties": False,
        }
        return root, registry

    def test_dynamic_scope_picks_outermost_anchor(self):
        root, registry = self._tree_schemas()
        good = {"kind": "a", "children": [{"kind": "b"}]}
        bad = {"kind": "a", "children": [{"kind": "nope"}]}
        self.assertTrue(validity(root, good, registry))
        self.assertFalse(validity(root, bad, registry))

    def test_dynamic_ref_propagates_unevaluated_properties(self):
        root, registry = self._tree_schemas()
        rogue = {"kind": "a", "children": [{"kind": "b", "extra": 1}]}
        self.assertFalse(validity(root, rogue, registry))

    def test_static_fallback_when_no_dynamic_anchor(self):
        schema = {
            "$defs": {
                "leaf": {"$anchor": "leaf", "type": "string"},
            },
            "properties": {"x": {"$dynamicRef": "#leaf"}},
        }
        self.assertTrue(validity(schema, {"x": "ok"}))
        self.assertFalse(validity(schema, {"x": 1}))


class UnevaluatedPropertiesTest(unittest.TestCase):
    def test_failed_anyof_branch_does_not_evaluate(self):
        schema = {
            "type": "object",
            "anyOf": [
                {"properties": {"a": {"type": "integer"}}, "required": ["a"]},
                {"properties": {"b": {"type": "string"}}, "required": ["b"]},
            ],
            "unevaluatedProperties": False,
        }
        self.assertTrue(validity(schema, {"a": 1}))
        # 'a' belongs to the passing branch; 'b' here is evaluated by branch 2.
        self.assertTrue(validity(schema, {"b": "x"}))
        # 'c' is not evaluated by any passing branch.
        self.assertFalse(validity(schema, {"a": 1, "c": 2}))

    def test_if_annotations_dont_propagate_but_then_does(self):
        # Per Draft 2020-12, 'if' produces no annotations; the taken branch
        # ('then'/'else') does. When 'if' fails and no 'else' exists, nothing
        # evaluates the properties, so unevaluatedProperties rejects them.
        schema_no_else = {
            "type": "object",
            "if": {"required": ["x"]},
            "unevaluatedProperties": False,
        }
        self.assertFalse(validity(schema_no_else, {"x": 1}))
        self.assertTrue(validity(schema_no_else, {}))

        schema_then = {
            "type": "object",
            "if": {"required": ["x"]},
            "then": {"properties": {"x": {"type": "integer"}}},
            "unevaluatedProperties": False,
        }
        # 'if' passes -> 'then' evaluates 'x'; unknown keys still fail.
        self.assertTrue(validity(schema_then, {"x": 1}))
        self.assertFalse(validity(schema_then, {"x": 1, "y": 2}))

    def test_additional_properties_evaluates(self):
        schema = {
            "type": "object",
            "properties": {"a": {"type": "integer"}},
            "additionalProperties": {"type": "string"},
            "unevaluatedProperties": False,
        }
        self.assertTrue(validity(schema, {"a": 1, "b": "s"}))
        self.assertFalse(validity(schema, {"a": 1, "b": 2}))


class ArrayApplicatorTest(unittest.TestCase):
    def test_prefix_items_then_items(self):
        schema = {
            "type": "array",
            "prefixItems": [{"type": "string"}, {"type": "boolean"}],
            "items": {"type": "integer"},
        }
        self.assertTrue(validity(schema, ["s", True, 1, 2]))
        self.assertFalse(validity(schema, [1, True]))           # prefix 0
        self.assertFalse(validity(schema, ["s", True, "x"]))   # items tail

    def test_unevaluated_items_with_prefix(self):
        schema = {
            "type": "array",
            "prefixItems": [{"type": "string"}],
            "unevaluatedItems": {"type": "integer"},
        }
        self.assertTrue(validity(schema, ["s", 1, 2]))
        self.assertFalse(validity(schema, ["s", "no"]))
        ok = validate_instance(schema, ["s", 1, 2])
        self.assertTrue(ok["evaluated_items"] is True)

    def test_contains_min_max(self):
        schema = {"type": "array", "contains": {"type": "integer"},
                  "minContains": 2, "maxContains": 3}
        self.assertTrue(validity(schema, [1, 2, "x"]))
        self.assertFalse(validity(schema, [1, "x"]))
        self.assertFalse(validity(schema, [1, 2, 3, 4]))
        # minContains 0 means containment is satisfied even with no matches.
        self.assertTrue(validity({"contains": {"type": "integer"},
                                  "minContains": 0}, ["x"]))

    def test_evaluated_items_annotation_shapes(self):
        prefix = validate_instance(
            {"prefixItems": [{"type": "string"}]}, ["s", 1])
        self.assertEqual(prefix["evaluated_items"], [0])
        full = validate_instance({"items": {"type": "integer"}}, [1, 2])
        self.assertIs(full["evaluated_items"], True)


class ApplicatorAndConditionalTest(unittest.TestCase):
    def test_one_of_cardinality(self):
        schema = {"oneOf": [{"type": "integer"}, {"type": "number"}]}
        self.assertFalse(validity(schema, 1))  # matches both
        self.assertTrue(validity(schema, 1.5))
        self.assertFalse(validity(schema, "x"))

    def test_if_then_else(self):
        schema = {"if": {"type": "integer"},
                  "then": {"minimum": 10},
                  "else": {"type": "string"}}
        self.assertTrue(validity(schema, 11))
        self.assertFalse(validity(schema, 3))
        self.assertTrue(validity(schema, "hi"))
        self.assertFalse(validity(schema, True))

    def test_dependent_schemas_and_required(self):
        schema = {
            "dependentSchemas": {"a": {"required": ["b"]}},
            "dependentRequired": {"c": ["d"]},
        }
        self.assertTrue(validity(schema, {"a": 1, "b": 2}))
        self.assertFalse(validity(schema, {"a": 1}))
        self.assertTrue(validity(schema, {"c": 1, "d": 2}))
        self.assertFalse(validity(schema, {"c": 1}))

    def test_all_of_and_not(self):
        schema = {"allOf": [{"type": "integer"}, {"minimum": 1}],
                  "not": {"const": 3}}
        self.assertTrue(validity(schema, 2))
        self.assertFalse(validity(schema, 3))
        self.assertFalse(validity(schema, 0))

    def test_property_names(self):
        schema = {"propertyNames": {"pattern": "^[a-z]+$"}}
        self.assertTrue(validity(schema, {"abc": 1}))
        self.assertFalse(validity(schema, {"ABC": 1}))


class CycleGuardTest(unittest.TestCase):
    def test_recursive_ref_on_nested_data_is_allowed(self):
        schema = {
            "$defs": {
                "node": {
                    "type": "object",
                    "properties": {"next": {"$ref": "#/$defs/node"}},
                }
            },
            "$ref": "#/$defs/node",
        }
        self.assertTrue(validity(schema, {"next": {"next": {}}}))
        self.assertFalse(validity(schema, {"next": {"next": 1}}))

    def test_non_descending_ref_cycle_is_rejected(self):
        # The ref loops without moving to a child instance location.
        schema = {
            "$defs": {
                "a": {"$ref": "#/$defs/b"},
                "b": {"$ref": "#/$defs/a"},
            },
            "$ref": "#/$defs/a",
        }
        rep = evaluate_case(case(schema, [1]))
        self.assertFalse(rep["schema_valid"])
        self.assertIn("cyclic", rep["error"])

    def test_self_ref_cycle_is_rejected(self):
        schema = {"$ref": "#"}
        rep = evaluate_case(case(schema, [{"x": 1}]))
        self.assertFalse(rep["schema_valid"])


class BooleanSchemaAndMiscTest(unittest.TestCase):
    def test_boolean_schemas(self):
        self.assertTrue(validity(True, "anything"))
        self.assertFalse(validity(False, "anything"))
        schema = {"additionalProperties": False,
                  "properties": {"a": True}}
        self.assertTrue(validity(schema, {"a": 1}))
        self.assertFalse(validity(schema, {"b": 1}))

    def test_multiple_of_and_pattern(self):
        self.assertTrue(validity({"multipleOf": 0.1}, 0.3))
        self.assertFalse(validity({"multipleOf": 3}, 7))
        self.assertTrue(validity({"pattern": "^ab"}, "abc"))
        self.assertFalse(validity({"pattern": "ab$"}, "abc"))

    def test_string_and_object_size_limits(self):
        self.assertTrue(validity({"minLength": 2, "maxLength": 3}, "ab"))
        self.assertFalse(validity({"maxLength": 1}, "ab"))
        self.assertTrue(validity({"minProperties": 1}, {"k": 1}))
        self.assertFalse(validity({"maxProperties": 1}, {"k": 1, "j": 2}))

    def test_malformed_schema_surfaces_schema_error(self):
        rep = evaluate_case(case({"type": "widget"}, [1]))
        self.assertFalse(rep["schema_valid"])
        self.assertIsInstance(rep["results"], list)
        with self.assertRaises(SchemaError):
            validate_instance({"required": ["a", "a"]}, {"a": 1})


class ExtraEdgeCaseTest(unittest.TestCase):
    def test_registry_pointer_ref(self):
        registry = {"https://x/common": {
            "$id": "https://x/common",
            "$defs": {"port": {"type": "integer", "minimum": 1}}}}
        schema = {"$ref": "https://x/common#/$defs/port"}
        self.assertTrue(validity(schema, 8080, registry))
        self.assertFalse(validity(schema, 0, registry))

    def test_unevaluated_items_across_prefix_contains_items(self):
        schema = {"prefixItems": [{"type": "string"}],
                  "contains": {"const": "z"},
                  "unevaluatedItems": {"type": "integer"}}
        self.assertTrue(validity(schema, ["a", "z", 1, 2]))
        self.assertFalse(validity(schema, ["a", "z", "nope"]))
        self.assertIs(
            validate_instance(schema, ["a", "z", 1, 2])["evaluated_items"], True)

    def test_deep_recursive_ref_is_finite_and_precise(self):
        tree = {"$defs": {"n": {"type": "object",
                                "properties": {"child": {"$ref": "#/$defs/n"}}}},
                "$ref": "#/$defs/n"}
        deep = {}
        cur = deep
        for _ in range(300):
            cur["child"] = {}
            cur = cur["child"]
        self.assertTrue(validity(tree, deep))
        cur = deep
        for _ in range(299):
            cur = cur["child"]
        cur["child"] = 5
        self.assertFalse(validity(tree, deep))

    def test_ref_siblings_with_unevaluated_properties(self):
        schema = {
            "$defs": {"base": {"type": "object",
                               "properties": {"a": {"type": "integer"}}}},
            "$ref": "#/$defs/base",
            "properties": {"b": {"type": "string"}},
            "unevaluatedProperties": False,
        }
        self.assertTrue(validity(schema, {"a": 1, "b": "x"}))
        self.assertFalse(validity(schema, {"a": 1, "c": 2}))

    def test_enum_in_object_survives_branch_failure(self):
        # enum on the root node applies even though anyOf branches disagree;
        # properties declared at the root remain evaluated regardless of branch.
        schema = {"type": "object",
                  "properties": {"kind": {"enum": ["plan", "call"]},
                                 "steps": {"type": "array"},
                                 "tool": {"type": "string"}},
                  "anyOf": [{"required": ["steps"]}, {"required": ["tool"]}],
                  "unevaluatedProperties": False}
        self.assertTrue(validity(schema, {"kind": "plan", "steps": []}))
        self.assertFalse(validity(schema, {"kind": "other", "steps": []}))
        self.assertFalse(validity(schema, {"kind": "plan", "rogue": 1}))


class CliTest(unittest.TestCase):
    def test_main_exit_codes_and_output(self):
        import io
        import contextlib
        from schema_check import main

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main([str(FIXTURES / "basic_tool_call.json")])
        # Schema is valid but one instance fails validation -> exit 1.
        self.assertEqual(code, 1)
        report = json.loads(buf.getvalue())
        self.assertEqual(report[0]["name"], "basic_tool_call")
        self.assertTrue(report[0]["schema_valid"])
        self.assertEqual(report[0]["valid_count"], 1)

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            code2 = main([str(FIXTURES / "structured_agent_2020.json")])
        # Schema itself is valid; invalid instances make the CLI exit 1.
        self.assertEqual(code2, 1)
        report2 = json.loads(buf2.getvalue())
        self.assertTrue(report2[0]["schema_valid"])
        self.assertEqual(report2[0]["valid_count"], 1)

    def test_main_without_args(self):
        from schema_check import main
        self.assertEqual(main([]), 2)


if __name__ == "__main__":
    unittest.main()
