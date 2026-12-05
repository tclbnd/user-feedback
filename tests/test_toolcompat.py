import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from toolcompat import CaseError, evaluate_case
from toolcompat.engine import (
    check_value,
    diff_schemas,
    fill_defaults,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def case(old, new, calls=()):
    return evaluate_case(
        {"name": "unit", "old_schema": old, "new_schema": new, "calls": list(calls)}
    )


def call(cid, args):
    return {"id": cid, "args": args}


def validate_only(schema, value):
    errors = []
    check_value(schema, value, "", errors)
    return sorted(set(errors))


class BasicCaseTest(unittest.TestCase):
    def test_schema_changes(self):
        rep = load("basic_toolcompat.json")
        self.assertEqual(rep["verdict"], "BREAKING")
        self.assertEqual([(c["path"], c["kind"]) for c in rep["changes"]],
                         [("/properties/lang", "REQUIRED_ADDED"), ("/properties/units", "PROPERTY_ADDED")])

    def test_call_results(self):
        rep = load("basic_toolcompat.json")
        codes = [[e["code"] for e in c["errors"]] for c in rep["calls"]]
        self.assertEqual(codes, [[], ["REQUIRED_MISSING"], ["TYPE_MISMATCH"], ["ENUM_MISMATCH"], ["OUT_OF_RANGE"]])
        self.assertEqual(rep["calls"][0]["args"]["units"], "metric")
        self.assertIsNone(rep["calls"][1]["args"])

    def test_root_must_be_object(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "old_schema": {"type": "array"}, "new_schema": {"type": "object"}, "calls": []})


class StrictFixtureTest(unittest.TestCase):
    def test_verdict_and_change_codes(self):
        rep = load("strict_toolcompat.json")
        self.assertEqual(rep["verdict"], "BREAKING")
        self.assertEqual(
            [(c["path"], c["kind"], c["level"]) for c in rep["changes"]],
            [
                ("/properties/attendees/items/properties/role", "ENUM_VALUE_REMOVED", "BREAKING"),
                ("/properties/duration", "RANGE_NARROWED", "BREAKING"),
                ("/properties/duration", "REQUIRED_ADDED", "BREAKING"),
                ("/properties/duration", "TYPE_NARROWED", "BREAKING"),
                ("/properties/location", "PROPERTY_ADDED", "COMPATIBLE"),
                ("/properties/options", "PROPERTY_ADDED", "COMPATIBLE"),
                ("/properties/priority", "ENUM_ADDED", "BREAKING"),
                ("/properties/room", "PROPERTY_REMOVED", "BREAKING"),
            ],
        )

    def test_call_outcomes(self):
        rep = load("strict_toolcompat.json")
        outcomes = {c["id"]: (c["ok"], [(e["path"], e["code"]) for e in c["errors"]])
                    for c in rep["calls"]}
        self.assertTrue(outcomes["s1"][0])
        self.assertEqual(outcomes["s2"], (False, [("/priority", "TYPE_MISMATCH")]))
        self.assertEqual(outcomes["s3"], (False, [("/duration", "OUT_OF_RANGE")]))
        self.assertEqual(outcomes["s4"], (False, [("/room", "ADDITIONAL_PROPERTY")]))
        self.assertEqual(outcomes["s5"], (False, [("/location", "AMBIGUOUS_ONEOF")]))
        self.assertEqual(outcomes["s6"], (False, [("/location", "NO_ONEOF_MATCH")]))
        self.assertEqual(outcomes["s7"], (False, [("/duration", "REQUIRED_MISSING")]))
        self.assertTrue(outcomes["s8"][0])

    def test_defaults_only_expand_caller_objects(self):
        rep = load("strict_toolcompat.json")
        by_id = {c["id"]: c for c in rep["calls"]}
        # s8 did not pass options: the default {} is inserted but never expanded.
        self.assertEqual(by_id["s8"]["args"]["options"], {})
        self.assertEqual(by_id["s8"]["args"]["notify"], False)
        # s1 passed options: nested defaults inside that object are still filled.
        self.assertEqual(by_id["s1"]["args"]["options"],
                         {"tz": "CET", "recurrence": "none"})
        # default inside caller-supplied array item objects is filled as well.
        self.assertEqual(by_id["s1"]["args"]["attendees"][0]["role"], "guest")

    def test_failed_calls_keep_input_untouched(self):
        doc = json.loads((FIXTURES / "strict_toolcompat.json").read_text(encoding="utf-8"))
        snapshot = json.dumps(doc, sort_keys=True)
        evaluate_case(doc)
        self.assertEqual(json.dumps(doc, sort_keys=True), snapshot)
        s4 = next(c for c in doc["calls"] if c["id"] == "s4")
        self.assertNotIn("notify", s4["args"])
        self.assertNotIn("options", s4["args"])


class DiffGradingTest(unittest.TestCase):
    def test_identical_schemas(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        self.assertEqual(case(schema, schema)["verdict"], "IDENTICAL")

    def test_type_narrow_widen_and_change(self):
        root = {"type": "object", "properties": {"x": {}}}
        narrowed = case(dict(root, properties={"x": {"type": "integer"}}),
                        dict(root, properties={"x": {"type": "boolean"}}))
        self.assertEqual(narrowed["changes"][0],
                         {"path": "/properties/x", "kind": "TYPE_CHANGED", "level": "BREAKING"})
        widened = case(dict(root, properties={"x": {"type": "integer"}}),
                       dict(root, properties={"x": {"type": "number"}}))
        self.assertEqual(widened["changes"][0],
                         {"path": "/properties/x", "kind": "TYPE_WIDENED", "level": "COMPATIBLE"})
        constrained = case(dict(root, properties={"x": {}}),
                           dict(root, properties={"x": {"type": "string"}}))
        self.assertEqual(constrained["changes"][0]["kind"], "TYPE_NARROWED")
        self.assertEqual(constrained["verdict"], "BREAKING")

    def test_enum_lifecycle(self):
        rep = case(
            {"type": "object", "properties": {"a": {"enum": [1, 2]}, "b": {"type": "string"}}},
            {"type": "object", "properties": {"a": {"enum": [2, 3]}, "b": {"type": "string", "enum": ["x"]}}},
        )
        self.assertEqual(
            sorted((c["path"], c["kind"], c["level"]) for c in rep["changes"]),
            [
                ("/properties/a", "ENUM_VALUE_ADDED", "COMPATIBLE"),
                ("/properties/a", "ENUM_VALUE_REMOVED", "BREAKING"),
                ("/properties/b", "ENUM_ADDED", "BREAKING"),
            ],
        )
        removed = case(
            {"type": "object", "properties": {"a": {"type": "string", "enum": ["x"]}}},
            {"type": "object", "properties": {"a": {"type": "string"}}},
        )
        self.assertEqual(removed["changes"][0]["kind"], "ENUM_REMOVED")
        self.assertEqual(removed["verdict"], "COMPATIBLE")

    def test_range_narrow_widen_with_exclusive_bounds(self):
        rep = case(
            {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0, "maximum": 10}}},
            {"type": "object", "properties": {"n": {"type": "integer", "exclusiveMinimum": 0, "maximum": 20}}},
        )
        kinds = {c["kind"] for c in rep["changes"]}
        self.assertEqual(kinds, {"RANGE_NARROWED"})
        widened = case(
            {"type": "object", "properties": {"n": {"type": "integer", "minimum": 5}}},
            {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}},
        )
        self.assertEqual(widened["changes"][0],
                         {"path": "/properties/n", "kind": "RANGE_WIDENED", "level": "COMPATIBLE"})

    def test_additional_properties_closing_and_opening(self):
        old = {"type": "object", "properties": {"a": {"type": "string"}}}
        new_closed = dict(old, additionalProperties=False)
        rep = case(old, new_closed)
        self.assertEqual(rep["changes"][0]["kind"], "ADDITIONAL_CLOSED")
        self.assertEqual(rep["verdict"], "BREAKING")
        opened = case(new_closed, old)
        self.assertEqual(opened["changes"][0]["kind"], "ADDITIONAL_OPENED")
        self.assertEqual(opened["verdict"], "COMPATIBLE")

    def test_property_removed_respects_additional_properties(self):
        old = {"type": "object", "properties": {"gone": {"type": "string"}}}
        open_new = {"type": "object", "properties": {}}
        closed_new = {"type": "object", "additionalProperties": False, "properties": {}}
        self.assertEqual(case(old, open_new)["changes"][0]["level"], "COMPATIBLE")
        self.assertEqual(case(old, closed_new)["changes"][0]["level"], "BREAKING")

    def test_required_added_and_removed_on_existing_property(self):
        old = {"type": "object", "properties": {"a": {"type": "string"}}, "required": []}
        new = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
        self.assertEqual(case(old, new)["changes"],
                         [{"path": "/properties/a", "kind": "REQUIRED_ADDED", "level": "BREAKING"}])
        self.assertEqual(case(new, old)["changes"],
                         [{"path": "/properties/a", "kind": "REQUIRED_REMOVED", "level": "COMPATIBLE"}])

    def test_composition_changes_and_items_recursion(self):
        branch_a = {"type": "object", "required": ["a"]}
        branch_b = {"type": "object", "required": ["b"]}
        rep = case(
            {"type": "object", "properties": {"v": {"oneOf": [branch_a]}}},
            {"type": "object", "properties": {"v": {"oneOf": [branch_a, branch_b]}}},
        )
        self.assertEqual(rep["changes"],
                         [{"path": "/properties/v/oneOf", "kind": "COMPOSITION_CHANGED", "level": "BREAKING"}])
        nested = case(
            {"type": "object", "properties": {"arr": {"type": "array", "items": {}}}},
            {"type": "object", "properties": {"arr": {"type": "array", "items": {"type": "string"}}}},
        )
        self.assertEqual(nested["changes"],
                         [{"path": "/properties/arr/items", "kind": "TYPE_NARROWED", "level": "BREAKING"}])

    def test_changes_sorted_by_path_then_kind(self):
        rep = case(
            {"type": "object", "properties": {"b": {"type": "integer"}, "a": {"type": "integer"}}},
            {"type": "object", "properties": {
                "b": {"type": "integer", "minimum": 0, "enum": [1, 2]},
                "a": {"type": "integer", "minimum": 0, "enum": [1, 2]},
            }},
        )
        keys = [(c["path"], c["kind"]) for c in rep["changes"]]
        self.assertEqual(keys, sorted(keys))


class InstanceValidationTest(unittest.TestCase):
    def test_boolean_is_not_integer_or_number(self):
        self.assertEqual(validate_only({"type": "integer"}, True), [("", "TYPE_MISMATCH")])
        self.assertEqual(validate_only({"type": "number"}, False), [("", "TYPE_MISMATCH")])
        self.assertEqual(validate_only({"type": "boolean"}, True), [])

    def test_integer_accepts_float_without_fraction(self):
        self.assertEqual(validate_only({"type": "integer"}, 3.0), [])
        self.assertEqual(validate_only({"type": "integer"}, 3.5), [("", "TYPE_MISMATCH")])

    def test_enum_uses_strict_json_equality(self):
        schema = {"type": "integer", "enum": [1, 2]}
        self.assertEqual(validate_only(schema, True), [("", "TYPE_MISMATCH")])
        self.assertEqual(validate_only(schema, 3), [("", "ENUM_MISMATCH")])
        self.assertEqual(validate_only({"enum": [1, 2]}, 1), [])

    def test_range_checks_including_exclusive_bounds(self):
        schema = {"type": "integer", "minimum": 1, "exclusiveMaximum": 5}
        self.assertEqual(validate_only(schema, 0), [("", "OUT_OF_RANGE")])
        self.assertEqual(validate_only(schema, 5), [("", "OUT_OF_RANGE")])
        self.assertEqual(validate_only(schema, 4), [])
        self.assertEqual(validate_only({"exclusiveMinimum": 5}, True), [])

    def test_additional_properties_and_required(self):
        schema = {"type": "object", "additionalProperties": False,
                  "properties": {"a": {"type": "string"}}, "required": ["a"]}
        self.assertEqual(validate_only(schema, {}), [("/a", "REQUIRED_MISSING")])
        self.assertEqual(validate_only(schema, {"a": "x", "b": 1}),
                         [("/b", "ADDITIONAL_PROPERTY")])

    def test_array_items_are_validated(self):
        schema = {"type": "array", "items": {"type": "integer"}}
        self.assertEqual(validate_only(schema, [1, "x", True]),
                         [("/1", "TYPE_MISMATCH"), ("/2", "TYPE_MISMATCH")])

    def test_oneof_match_count_and_anyof(self):
        branches = [
            {"type": "object", "required": ["room"]},
            {"type": "object", "required": ["url"]},
        ]
        self.assertEqual(validate_only({"oneOf": branches}, {"room": "R1"}), [])
        self.assertEqual(validate_only({"oneOf": branches}, {"room": "R1", "url": "u"}),
                         [("", "AMBIGUOUS_ONEOF")])
        self.assertEqual(validate_only({"oneOf": branches}, {"floor": 1}),
                         [("", "NO_ONEOF_MATCH")])
        self.assertEqual(validate_only({"anyOf": branches}, {"floor": 1}),
                         [("", "NO_ANYOF_MATCH")])
        self.assertEqual(validate_only({"anyOf": branches}, {"room": "R1", "url": "u"}), [])

    def test_type_mismatch_reports_only_type_code(self):
        schema = {"type": "object", "required": ["a"], "properties": {"a": {"type": "string"}}}
        self.assertEqual(validate_only(schema, []), [("", "TYPE_MISMATCH")])

    def test_errors_sorted_and_deduplicated(self):
        schema = {"type": "object", "additionalProperties": False, "properties": {}}
        self.assertEqual(validate_only(schema, {"z": 1, "a": 2}),
                         [("/a", "ADDITIONAL_PROPERTY"), ("/z", "ADDITIONAL_PROPERTY")])


class DefaultFillingTest(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "properties": {
            "top": {"type": "string", "default": "d"},
            "opts": {
                "type": "object",
                "default": {},
                "properties": {
                    "inner": {"type": "string", "default": "nested"},
                },
            },
            "arr": {"type": "array", "items": {
                "type": "object",
                "properties": {"mark": {"type": "boolean", "default": True}},
            }},
        },
    }

    def test_inserted_default_object_is_not_expanded(self):
        value = {}
        fill_defaults(self.SCHEMA, value)
        self.assertEqual(value, {"top": "d", "opts": {}})

    def test_caller_supplied_object_gets_nested_defaults(self):
        value = {"opts": {"inner": "keep"}, "arr": [{}]}
        fill_defaults(self.SCHEMA, value)
        self.assertEqual(value["opts"]["inner"], "keep")
        self.assertTrue(value["arr"][0]["mark"])
        self.assertEqual(value["top"], "d")

    def test_defaults_are_independent_copies(self):
        schema = {"type": "object", "properties": {"cfg": {"default": {"k": [1, 2]}}}}
        first, second = {}, {}
        fill_defaults(schema, first)
        fill_defaults(schema, second)
        first["cfg"]["k"].append(3)
        self.assertEqual(second["cfg"]["k"], [1, 2])

    def test_evaluate_fills_only_after_successful_validation(self):
        rep = case(self.SCHEMA, self.SCHEMA, [
            call("ok", {"arr": [{}]}),
            call("bad", {"arr": "wrong"}),
        ])
        ok, bad = rep["calls"]
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["args"]["opts"], {})
        self.assertTrue(ok["args"]["arr"][0]["mark"])
        self.assertFalse(bad["ok"])
        self.assertIsNone(bad["args"])
        self.assertEqual(bad["errors"], [{"path": "/arr", "code": "TYPE_MISMATCH"}])

    def test_evaluate_does_not_mutate_input_document(self):
        doc = {"name": "imm", "old_schema": self.SCHEMA, "new_schema": self.SCHEMA,
               "calls": [call("c1", {})]}
        snapshot = json.dumps(doc, sort_keys=True)
        evaluate_case(doc)
        self.assertEqual(json.dumps(doc, sort_keys=True), snapshot)
        self.assertEqual(doc["calls"][0]["args"], {})


class InputValidationTest(unittest.TestCase):
    def _base(self, **overrides):
        doc = {"name": "t", "old_schema": {"type": "object"},
               "new_schema": {"type": "object"}, "calls": []}
        doc.update(overrides)
        return doc

    def test_name_calls_and_root_type(self):
        for bad in (
            self._base(name=""),
            self._base(name=1),
            self._base(old_schema={"type": "array"}),
            self._base(calls=[{"id": "x"}]),
            self._base(calls=[{"args": {}}]),
            self._base(calls=[{"id": "a", "args": {}}, {"id": "a", "args": {}}]),
        ):
            with self.assertRaises(CaseError):
                evaluate_case(bad)

    def test_schema_keyword_whitelist_and_shapes(self):
        for bad_schema in (
            {"type": "object", "properties": {"a": {"foo": 1}}},
            {"type": "object", "required": "x"},
            {"type": "object", "enum": "no"},
            {"type": "object", "minimum": "1"},
            {"type": "object", "oneOf": []},
            {"type": "object", "additionalProperties": "yes"},
        ):
            with self.assertRaises(CaseError):
                evaluate_case(self._base(new_schema=bad_schema))

    def test_subschemas_in_applicators_are_checked(self):
        with self.assertRaises(CaseError):
            evaluate_case(self._base(new_schema={
                "type": "object",
                "properties": {"v": {"oneOf": [{"type": "nope"}]}},
            }))


class CliContractTest(unittest.TestCase):
    def _run(self, argv):
        from toolcompat_check import main
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue()

    def test_no_arguments_exits_two(self):
        self.assertEqual(self._run([])[0], 2)

    def test_valid_and_invalid_files_exit_codes(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            good = Path(tmp) / "good.json"
            good.write_text(json.dumps({
                "name": "g", "old_schema": {"type": "object"},
                "new_schema": {"type": "object"}, "calls": [],
            }), encoding="utf-8")
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            code, out = self._run([str(good), str(bad)])
            self.assertEqual(code, 1)
            reports = json.loads(out)
            self.assertTrue(reports[0]["valid"])
            self.assertFalse(reports[1]["valid"])
            self.assertIsNotNone(reports[1]["error"])
            self.assertIsNone(reports[1]["calls"])
            code_good, out_good = self._run([str(good)])
            self.assertEqual(code_good, 0)
            self.assertEqual(json.loads(out_good)[0]["verdict"], "IDENTICAL")


if __name__ == "__main__":
    unittest.main()
