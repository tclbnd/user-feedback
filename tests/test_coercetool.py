import contextlib
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout

# Allow running this file directly (`python3 tests/test_coercetool.py`) as
# well as via `python3 -m unittest discover`.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from coercetool import coerce_arguments, run_operations  # noqa: E402
import coercetool_check  # noqa: E402

FIXTURE_DIR = os.path.join(_ROOT, "fixtures")


def error_pairs(result):
    return [(e["path"], e["code"]) for e in result["errors"]]


def error_codes(result):
    return [e["code"] for e in result["errors"]]


class TestCoerceToolBasic(unittest.TestCase):
    def test_basic_int_string_coerce(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        res = coerce_arguments(schema, {"n": "42"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], {"n": 42})
        self.assertEqual(res["coercions"], 1)

    def test_missing_required_fails(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        res = coerce_arguments(schema, {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["coercions"], 0)
        self.assertIsNone(res["value"])
        self.assertIn(("/n", "REQUIRED"), error_pairs(res))

    def test_result_envelope_shape(self):
        res = coerce_arguments({"type": "string"}, "ok")
        self.assertEqual(set(res.keys()), {"op", "ok", "coercions", "value", "errors"})
        self.assertEqual(res["op"], "coerce")
        self.assertEqual(res["errors"], [])

        bad = coerce_arguments({"type": "integer"}, "x")
        self.assertEqual(bad["coercions"], 0)
        self.assertIsNone(bad["value"])
        self.assertEqual(set(bad["errors"][0].keys()), {"path", "code"})


class TestIntegerStrictness(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "properties": {
            "n": {"type": "integer", "minimum": 1},
        },
        "required": ["n"],
    }

    def test_exact_int_zero_cost(self):
        res = coerce_arguments(self.SCHEMA, {"n": 42})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"]["n"], 42)
        self.assertIsInstance(res["value"]["n"], int)
        self.assertEqual(res["coercions"], 0)

    def test_bool_is_not_integer(self):
        # Regression: bool(True) was previously accepted as 1.
        res = coerce_arguments(self.SCHEMA, {"n": True})
        self.assertFalse(res["ok"])
        self.assertIn(("/n", "TYPE_ERROR"), error_pairs(res))

    def test_string_integer_grammar(self):
        for raw, expected in [("42", 42), ("+7", 7), ("-3", -3), ("  007 ", 7), ("0", 0)]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "integer"}, raw)
                self.assertTrue(res["ok"], res["errors"])
                self.assertEqual(res["value"], expected)
                self.assertEqual(res["coercions"], 1)

    def test_integral_float_accepted_with_cost(self):
        res = coerce_arguments({"type": "integer"}, 5.0)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], 5)
        self.assertIsInstance(res["value"], int)
        self.assertEqual(res["coercions"], 1)

    def test_non_integral_float_rejected(self):
        res = coerce_arguments({"type": "integer"}, 5.5)
        self.assertFalse(res["ok"])
        self.assertEqual(error_pairs(res), [("", "TYPE_ERROR")])

    def test_decimal_string_is_not_truncated(self):
        # Regression: int(float("3.14")) silently became 3.
        res = coerce_arguments({"type": "integer"}, "3.14")
        self.assertFalse(res["ok"])
        self.assertEqual(res["value"], None)
        self.assertEqual(error_pairs(res), [("", "TYPE_ERROR")])

    def test_invalid_integer_strings_rejected(self):
        for raw in ["", "   ", "abc", "12a", "1_000", "0x10", "1.0", "--1"]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "integer"}, raw)
                self.assertFalse(res["ok"], msg=f"should reject {raw!r}")
                self.assertEqual(error_codes(res), ["TYPE_ERROR"])

    def test_null_list_dict_rejected_as_integer(self):
        for raw in [None, [], {}]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "integer"}, raw)
                self.assertFalse(res["ok"])

    def test_strict_mode_allows_only_exact_int(self):
        schema = {"type": "integer"}
        self.assertTrue(coerce_arguments(schema, 10, mode="strict")["ok"])
        for raw in ["10", 5.0, True, False]:
            with self.subTest(raw=raw):
                res = coerce_arguments(schema, raw, mode="strict")
                self.assertFalse(res["ok"], msg=f"strict should reject {raw!r}")
                self.assertEqual(error_codes(res), ["TYPE_ERROR"])

    def test_minimum_validated_after_coercion(self):
        res = coerce_arguments(
            {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1}}},
            {"limit": "0"},
        )
        self.assertFalse(res["ok"])
        self.assertIn(("/limit", "CONSTRAINT_ERROR"), error_pairs(res))

        ok = coerce_arguments(
            {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1}}},
            {"limit": "1"},
        )
        self.assertTrue(ok["ok"], ok["errors"])
        self.assertEqual(ok["value"]["limit"], 1)


class TestNumberCoercion(unittest.TestCase):
    def test_decimal_string(self):
        res = coerce_arguments({"type": "number"}, "3.14")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], 3.14)
        self.assertIsInstance(res["value"], float)
        self.assertEqual(res["coercions"], 1)

    def test_exponent_and_leading_dot(self):
        for raw, expected in [("1e3", 1000.0), (".5", 0.5), ("5.", 5.0), ("+2.5", 2.5)]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "number"}, raw)
                self.assertTrue(res["ok"], res["errors"])
                self.assertEqual(res["value"], expected)

    def test_numeric_inputs_cost_zero_and_preserved(self):
        res = coerce_arguments({"type": "number"}, 42)
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], 42)
        self.assertIsInstance(res["value"], int)
        self.assertEqual(res["coercions"], 0)

        res = coerce_arguments({"type": "number"}, 2.5)
        self.assertEqual(res["value"], 2.5)
        self.assertEqual(res["coercions"], 0)

    def test_bool_rejected(self):
        self.assertFalse(coerce_arguments({"type": "number"}, True)["ok"])
        self.assertFalse(coerce_arguments({"type": "number"}, False)["ok"])

    def test_non_finite_and_underscore_strings_rejected(self):
        for raw in ["NaN", "nan", "Infinity", "-Infinity", "1_000", "inf"]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "number"}, raw)
                self.assertFalse(res["ok"], msg=f"should reject {raw!r}")

    def test_bounds(self):
        schema = {"type": "number", "minimum": 0, "maximum": 10}
        for raw, ok in [(0, True), (10, True), ("5", True), (-0.1, False), (10.1, False)]:
            with self.subTest(raw=raw):
                res = coerce_arguments(schema, raw)
                self.assertEqual(res["ok"], ok, msg=f"{raw!r}: {res['errors']}")


class TestBooleanAndNull(unittest.TestCase):
    def test_bool_passthrough(self):
        for raw in [True, False]:
            res = coerce_arguments({"type": "boolean"}, raw)
            self.assertTrue(res["ok"])
            self.assertIs(res["value"], raw)
            self.assertEqual(res["coercions"], 0)

    def test_string_bool_tokens(self):
        cases = {
            "true": True, "TRUE": True, "  True ": True, "1": True,
            "false": False, "False": False, "  FALSE ": False, "0": False,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "boolean"}, raw)
                self.assertTrue(res["ok"], res["errors"])
                self.assertIs(res["value"], expected)
                self.assertEqual(res["coercions"], 1)

    def test_string_false_must_not_become_true(self):
        # Headline regression: bool("false") == True in the baseline.
        res = coerce_arguments({"type": "boolean"}, "false")
        self.assertTrue(res["ok"])
        self.assertIs(res["value"], False)

    def test_boolean_rejects_other_values(self):
        for raw in ["yes", "no", "2", "maybe", 1, 0, None, []]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "boolean"}, raw)
                self.assertFalse(res["ok"], msg=f"should reject {raw!r}")

    def test_strict_boolean(self):
        self.assertTrue(coerce_arguments({"type": "boolean"}, True, mode="strict")["ok"])
        res = coerce_arguments({"type": "boolean"}, "true", mode="strict")
        self.assertFalse(res["ok"])

    def test_null_coercion(self):
        self.assertEqual(coerce_arguments({"type": "null"}, None)["coercions"], 0)
        for raw in ["null", "NULL", " Null "]:
            res = coerce_arguments({"type": "null"}, raw)
            self.assertTrue(res["ok"], res["errors"])
            self.assertIsNone(res["value"])
            self.assertEqual(res["coercions"], 1)
        self.assertFalse(coerce_arguments({"type": "null"}, "nil")["ok"])
        self.assertFalse(coerce_arguments({"type": "null"}, "null", mode="strict")["ok"])


class TestStringCoercion(unittest.TestCase):
    def test_string_passthrough(self):
        res = coerce_arguments({"type": "string"}, "hello")
        self.assertEqual(res["value"], "hello")
        self.assertEqual(res["coercions"], 0)

    def test_scalar_to_string(self):
        cases = [(42, "42"), (3.14, "3.14"), (True, "true"), (False, "false")]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "string"}, raw)
                self.assertTrue(res["ok"], res["errors"])
                self.assertEqual(res["value"], expected)
                self.assertEqual(res["coercions"], 1)

    def test_unsupported_sources_rejected(self):
        for raw in [None, ["a"], {"a": 1}]:
            with self.subTest(raw=raw):
                res = coerce_arguments({"type": "string"}, raw)
                self.assertFalse(res["ok"])
                self.assertIn(("", "TYPE_ERROR"), error_pairs(res))

    def test_strict_rejects_scalar_conversion(self):
        res = coerce_arguments({"type": "string"}, 42, mode="strict")
        self.assertFalse(res["ok"])


class TestContainersAndJsonUnwrap(unittest.TestCase):
    def test_array_of_typed_items(self):
        schema = {"type": "array", "items": {"type": "integer"}}
        res = coerce_arguments(schema, ["1", 2.0, 3])
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], [1, 2, 3])
        # "1" string + 2.0 integral float each cost 1; 3 is exact.
        self.assertEqual(res["coercions"], 2)

    def test_stringified_array_unwrapped_once_then_items(self):
        schema = {"type": "array", "items": {"type": "integer"}}
        res = coerce_arguments(schema, '["1", 2.0]')
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], [1, 2])
        # unwrap(1) + "1"(1) + 2.0(1) = 3
        self.assertEqual(res["coercions"], 3)

    def test_stringified_array_invalid_json(self):
        res = coerce_arguments({"type": "array", "items": {"type": "integer"}}, '[1, "x')
        self.assertFalse(res["ok"])
        self.assertIn(("", "TYPE_ERROR"), error_pairs(res))

    def test_stringified_array_wrong_container(self):
        res = coerce_arguments({"type": "array"}, '{"a": 1}')
        self.assertFalse(res["ok"])
        self.assertIn(("", "TYPE_ERROR"), error_pairs(res))

    def test_stringified_object_unwrap(self):
        schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
        res = coerce_arguments(schema, '{"a": "7"}')
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], {"a": 7})
        # object unwrap 1 + "7" -> int 1
        self.assertEqual(res["coercions"], 2)

    def test_object_requires_dict(self):
        res = coerce_arguments({"type": "object"}, [1, 2])
        self.assertFalse(res["ok"])
        self.assertIn(("", "TYPE_ERROR"), error_pairs(res))

    def test_array_bounds(self):
        schema = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 3}
        self.assertTrue(coerce_arguments(schema, [1, 2])["ok"])
        self.assertTrue(coerce_arguments(schema, [1, 2, 3])["ok"])
        self.assertIn(("", "CONSTRAINT_ERROR"),
                      error_pairs(coerce_arguments(schema, [1])))
        self.assertIn(("", "CONSTRAINT_ERROR"),
                      error_pairs(coerce_arguments(schema, [1, 2, 3, 4])))

    def test_nested_error_path(self):
        schema = {
            "type": "object",
            "properties": {
                "outer": {
                    "type": "object",
                    "properties": {"inner": {"type": "integer"}},
                }
            },
        }
        res = coerce_arguments(schema, {"outer": {"inner": "bad"}})
        self.assertFalse(res["ok"])
        self.assertIn(("/outer/inner", "TYPE_ERROR"), error_pairs(res))

    def test_rfc6901_pointer_escaping(self):
        schema = {"type": "object", "properties": {"a/b": {"type": "integer"}, "c~d": {"type": "integer"}}}
        res = coerce_arguments(schema, {"a/b": "x", "c~d": "y"})
        self.assertFalse(res["ok"])
        paths = {p for p, _ in error_pairs(res)}
        self.assertIn("/a~1b", paths)
        self.assertIn("/c~0d", paths)


class TestAliasesAndObjectRules(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "required": ["q"],
        "additionalProperties": False,
        "properties": {
            "q": {"type": "string", "aliases": ["query"]},
            "n": {"type": "integer", "aliases": ["count", "num"]},
        },
    }

    def test_alias_maps_to_canonical(self):
        res = coerce_arguments(self.SCHEMA, {"query": "rag"})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], {"q": "rag"})
        self.assertEqual(res["coercions"], 1)  # alias mapping only

    def test_alias_then_value_coercion(self):
        res = coerce_arguments(self.SCHEMA, {"query": "rag", "count": "5"})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], {"q": "rag", "n": 5})
        # query mapping(1) + count mapping(1) + "5"->int(1)
        self.assertEqual(res["coercions"], 3)

    def test_primary_and_alias_conflict(self):
        res = coerce_arguments(self.SCHEMA, {"q": "primary", "query": "alias"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["value"], None)
        self.assertIn(("/q", "ALIAS_CONFLICT"), error_pairs(res))

    def test_two_distinct_aliases_conflict(self):
        res = coerce_arguments(self.SCHEMA, {"count": "1", "num": "2"})
        self.assertFalse(res["ok"])
        self.assertIn(("/n", "ALIAS_CONFLICT"), error_pairs(res))

    def test_alias_consumed_under_additional_properties_false(self):
        res = coerce_arguments(self.SCHEMA, {"query": "x", "count": 1})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], {"q": "x", "n": 1})

    def test_unknown_property_rejected(self):
        res = coerce_arguments(self.SCHEMA, {"q": "x", "rogue": 1})
        self.assertFalse(res["ok"])
        self.assertIn(("/rogue", "CONSTRAINT_ERROR"), error_pairs(res))

    def test_alias_not_mapped_in_strict_mode(self):
        res = coerce_arguments(self.SCHEMA, {"query": "rag"}, mode="strict")
        self.assertFalse(res["ok"])
        pairs = error_pairs(res)
        self.assertIn(("/q", "REQUIRED"), pairs)
        self.assertTrue(all(code != "ALIAS_CONFLICT" for _, code in pairs))

    def test_required_missing_path_is_field_pointer(self):
        res = coerce_arguments(self.SCHEMA, {})
        self.assertFalse(res["ok"])
        self.assertIn(("/q", "REQUIRED"), error_pairs(res))


class TestDefaults(unittest.TestCase):
    def test_missing_default_filled_at_zero_cost(self):
        schema = {
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["Fast", "Deep"], "default": "Fast"}},
        }
        res = coerce_arguments(schema, {})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], {"mode": "Fast"})
        self.assertEqual(res["coercions"], 0)

    def test_provided_value_wins_over_default(self):
        schema = {
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["Fast", "Deep"], "default": "Fast"}},
        }
        res = coerce_arguments(schema, {"mode": "deep"})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"]["mode"], "Deep")
        self.assertEqual(res["coercions"], 1)  # enum case correction

    def test_required_field_with_default_is_filled(self):
        schema = {
            "type": "object",
            "required": ["n"],
            "properties": {"n": {"type": "integer", "default": 1}},
        }
        res = coerce_arguments(schema, {})
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], {"n": 1})
        self.assertEqual(res["coercions"], 0)

    def test_default_is_validated(self):
        schema = {"type": "object", "properties": {"mode": {"enum": ["a"], "default": "b"}}}
        res = coerce_arguments(schema, {})
        self.assertFalse(res["ok"])
        self.assertIn(("/mode", "CONSTRAINT_ERROR"), error_pairs(res))


class TestEnum(unittest.TestCase):
    def test_exact_match_zero_cost(self):
        schema = {"type": "string", "enum": ["Fast", "Deep"]}
        res = coerce_arguments(schema, "Fast")
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], "Fast")
        self.assertEqual(res["coercions"], 0)

    def test_unique_case_normalization(self):
        schema = {"type": "string", "enum": ["Fast", "Deep"]}
        for raw, canonical in [("deep", "Deep"), ("DEEP", "Deep"), ("fast", "Fast")]:
            with self.subTest(raw=raw):
                res = coerce_arguments(schema, raw)
                self.assertTrue(res["ok"], res["errors"])
                self.assertEqual(res["value"], canonical)
                self.assertEqual(res["coercions"], 1)

    def test_ambiguous_case_matches(self):
        schema = {
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["Fast", "fast"]}},
        }
        res = coerce_arguments(schema, {"mode": "FAST"})
        self.assertFalse(res["ok"])
        self.assertIn(("/mode", "ENUM_AMBIGUOUS"), error_pairs(res))

    def test_enum_no_match(self):
        res = coerce_arguments({"type": "string", "enum": ["Fast", "Deep"]}, "Slow")
        self.assertFalse(res["ok"])
        self.assertEqual(error_pairs(res), [("", "CONSTRAINT_ERROR")])

    def test_numeric_enum_exact(self):
        res = coerce_arguments({"enum": [1, 2, 3]}, 2)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], 2)
        self.assertEqual(res["coercions"], 0)

    def test_bool_does_not_match_int_enum(self):
        res = coerce_arguments({"enum": [1, 2]}, True)
        self.assertFalse(res["ok"])


class TestStringLengthConstraints(unittest.TestCase):
    SCHEMA = {"type": "string", "minLength": 3, "maxLength": 5}

    def test_bounds_boundaries(self):
        self.assertTrue(coerce_arguments(self.SCHEMA, "abc")["ok"])
        self.assertTrue(coerce_arguments(self.SCHEMA, "abcde")["ok"])
        self.assertIn(("", "CONSTRAINT_ERROR"),
                      error_pairs(coerce_arguments(self.SCHEMA, "ab")))
        self.assertIn(("", "CONSTRAINT_ERROR"),
                      error_pairs(coerce_arguments(self.SCHEMA, "abcdef")))


class TestAnyOf(unittest.TestCase):
    def test_picks_integer_zero_cost_over_string_coercion(self):
        # Fixture op2 `val: 42` case.
        schema = {"anyOf": [{"type": "string"}, {"type": "integer"}]}
        res = coerce_arguments(schema, 42)
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], 42)
        self.assertIsInstance(res["value"], int)
        self.assertEqual(res["coercions"], 0)

    def test_string_value_uses_string_branch(self):
        schema = {"anyOf": [{"type": "integer"}, {"type": "string"}]}
        res = coerce_arguments(schema, "hello")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], "hello")
        self.assertEqual(res["coercions"], 0)

    def test_minimum_cost_wins_even_if_later_branch(self):
        # "42" is a string already (cost 0 on string branch) but needs a
        # conversion (cost 1) on the integer branch -> string branch wins.
        schema = {"anyOf": [{"type": "integer"}, {"type": "string"}]}
        res = coerce_arguments(schema, "42")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], "42")
        self.assertIsInstance(res["value"], str)
        self.assertEqual(res["coercions"], 0)

    def test_tie_keeps_declaration_order(self):
        # Both branches coerce "3" with cost 1; number yields 3.0, integer 3.
        schema = {"anyOf": [{"type": "number"}, {"type": "integer"}]}
        res = coerce_arguments(schema, "3")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], 3.0)
        self.assertIsInstance(res["value"], float)
        self.assertEqual(res["coercions"], 1)

    def test_decimal_string_accepted_by_number_branch(self):
        schema = {"anyOf": [{"type": "integer"}, {"type": "number"}]}
        res = coerce_arguments(schema, "3.14")
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["value"], 3.14)
        self.assertEqual(res["coercions"], 1)

    def test_all_branches_fail_reports_anyof_failed(self):
        schema = {"anyOf": [{"type": "integer"}, {"type": "boolean"}]}
        res = coerce_arguments(schema, "not-a-number")
        self.assertFalse(res["ok"])
        self.assertEqual(error_pairs(res), [("", "ANYOF_FAILED")])

    def test_anyof_failure_path_inside_object(self):
        schema = {"type": "object", "properties": {"val": {"anyOf": [{"type": "integer"}]}}}
        res = coerce_arguments(schema, {"val": {"unexpected": True}})
        self.assertFalse(res["ok"])
        self.assertIn(("/val", "ANYOF_FAILED"), error_pairs(res))

    def test_strict_anyof_only_exact_branch(self):
        # 42 is neither a string nor a bool under strict typing, so both
        # branches (which would coerce it in coerce mode) are invalid.
        schema = {"anyOf": [{"type": "string"}, {"type": "boolean"}]}
        res = coerce_arguments(schema, 42, mode="strict")
        self.assertFalse(res["ok"])
        self.assertEqual(error_pairs(res), [("", "ANYOF_FAILED")])

        # In coerce mode the string branch converts 42 -> "42" (cost 1).
        relaxed = coerce_arguments(schema, 42, mode="coerce")
        self.assertTrue(relaxed["ok"], relaxed["errors"])
        self.assertEqual(relaxed["value"], "42")
        self.assertEqual(relaxed["coercions"], 1)


class TestFixturePayloadsEndToEnd(unittest.TestCase):
    def _run_cli(self, *names):
        paths = [os.path.join(FIXTURE_DIR, name) for name in names]
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = coercetool_check.main(paths)
        return rc, json.loads(stdout.getvalue())

    def test_basic_fixture_output(self):
        rc, reports = self._run_cli("basic_coercetool.json")
        self.assertEqual(rc, 0)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["name"], "basic_coercetool")
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        result = report["results"][0]
        self.assertTrue(result["ok"])
        self.assertEqual(result["coercions"], 1)
        self.assertEqual(result["value"], {"query": "hello", "limit": 10})
        self.assertEqual(result["errors"], [])

    def test_strict_fixture_output(self):
        rc, reports = self._run_cli("strict_coercetool.json")
        self.assertEqual(rc, 0)
        report = reports[0]
        self.assertEqual(report["name"], "strict_coercetool")
        self.assertTrue(report["valid"])
        self.assertEqual(len(report["results"]), 2)

        first = report["results"][0]
        self.assertTrue(first["ok"], first["errors"])
        self.assertEqual(first["coercions"], 6)
        self.assertEqual(
            first["value"],
            {"q": "rag", "dry_run": False, "tags": [1, 2], "mode": "Deep"},
        )
        self.assertEqual(first["errors"], [])

        second = report["results"][1]
        self.assertFalse(second["ok"])
        self.assertEqual(second["coercions"], 0)
        self.assertIsNone(second["value"])
        self.assertEqual(
            second["errors"],
            [
                {"path": "/count", "code": "TYPE_ERROR"},
                {"path": "/flag", "code": "TYPE_ERROR"},
            ],
        )

    def test_both_fixtures_together(self):
        rc, reports = self._run_cli("basic_coercetool.json", "strict_coercetool.json")
        self.assertEqual(rc, 0)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_coercetool", "strict_coercetool"])

    def test_cli_no_args_exit_code_2(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = coercetool_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", stderr.getvalue())

    def test_cli_missing_file_report_invalid_and_exit_1(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = coercetool_check.main([os.path.join(FIXTURE_DIR, "nope.json")])
        self.assertEqual(rc, 1)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertTrue(reports[0]["error"])

    def test_run_operations_matches_entrypoint(self):
        with open(os.path.join(FIXTURE_DIR, "basic_coercetool.json"), encoding="utf-8") as fh:
            payload = json.load(fh)
        results = run_operations(payload["operations"])
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

