"""Unit tests for yamlcore: YAML 1.2 Core Schema parser hardening."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from yamlcore import parse_yaml_stream, evaluate_case  # noqa: E402
from yamlcore.scalars import (  # noqa: E402
    YamlParseError,
    YamlSchemaError,
    decode_double_quoted,
    resolve_plain,
)

FIXTURES = ROOT / "fixtures"


def parse(yaml_text, max_expanded_nodes=1000):
    return parse_yaml_stream(yaml_text, max_expanded_nodes=max_expanded_nodes)


def error_code(yaml_text, **kwargs):
    result = parse(yaml_text, **kwargs)
    assert result["ok"] is False, result
    return result["error_code"]


class BasicYamlTest(unittest.TestCase):
    def test_flat_mapping(self):
        r = parse("service: api\nport: 8080\nenabled: true\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["documents"], [{"service": "api", "port": 8080, "enabled": True}])

    def test_empty_stream(self):
        r = parse("# comment only\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["documents"], [])

    def test_empty_string(self):
        r = parse("")
        self.assertTrue(r["ok"])
        self.assertEqual(r["documents"], [])


class CoreScalarResolutionTest(unittest.TestCase):
    def assert_one_doc(self, yaml_text, expected):
        r = parse(yaml_text)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [expected])

    def test_yaml11_boolean_words_are_plain_strings(self):
        # The incident root cause: yes/no/on/off were coerced to booleans.
        for word in ("yes", "no", "on", "off", "y", "n", "YES", "Yes",
                     "NO", "No", "ON", "On", "OFF", "Off"):
            r = parse(f"k: {word}\n")
            self.assertTrue(r["ok"], (word, r))
            self.assertEqual(r["documents"][0]["k"], word, word)
            self.assertIsInstance(r["documents"][0]["k"], str)

    def test_core_boolean_literals(self):
        for literal, value in (
            ("true", True), ("True", True), ("TRUE", True),
            ("false", False), ("False", False), ("FALSE", False),
        ):
            self.assert_one_doc(f"k: {literal}\n", {"k": value})

    def test_null_literals_and_empty_value(self):
        for literal in ("null", "Null", "NULL", "~"):
            self.assert_one_doc(f"k: {literal}\n", {"k": None})
        self.assert_one_doc("k:\n", {"k": None})
        self.assert_one_doc("k:   \n", {"k": None})

    def test_decimal_integers_keep_leading_zero(self):
        self.assert_one_doc("a: 8080\n", {"a": 8080})
        # YAML 1.2 Core base-10: 010 is ten, not the YAML 1.1 octal eight.
        self.assert_one_doc("a: 010\n", {"a": 10})
        self.assert_one_doc("a: +5\nb: -3\n", {"a": 5, "b": -3})
        self.assertIsInstance(parse("a: 010\n")["documents"][0]["a"], int)

    def test_octal_and_hex_integers(self):
        self.assert_one_doc("a: 0o10\n", {"a": 8})
        self.assert_one_doc("a: 0o77\n", {"a": 63})
        self.assert_one_doc("a: 0x1F\n", {"a": 31})
        self.assert_one_doc("a: -0x10\nb: +0o7\n", {"a": -16, "b": 7})

    def test_finite_floats(self):
        r = parse("a: 1.5\nb: .5\nc: 1.\nd: 1e3\ne: -2.0e-2\nf: 1.2E+3\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0], {
            "a": 1.5, "b": 0.5, "c": 1.0, "d": 1000.0,
            "e": -0.02, "f": 1200.0,
        })
        self.assertIsInstance(r["documents"][0]["a"], float)

    def test_non_finite_floats_rejected(self):
        for literal in (".inf", "-.inf", "+.inf", ".Inf", ".INF",
                        ".nan", ".NaN", ".NAN", "1e999"):
            code = error_code(f"k: {literal}\n")
            self.assertEqual(code, "NON_FINITE_FLOAT", literal)

    def test_quoted_scalars_are_always_strings(self):
        self.assert_one_doc(
            'a: "true"\nb: \'yes\'\nc: "123"\nd: \'on\'\ne: "false"\n',
            {"a": "true", "b": "yes", "c": "123", "d": "on", "e": "false"},
        )

    def test_single_quoted_doubled_quote(self):
        self.assert_one_doc("a: 'it''s ok'\n", {"a": "it's ok"})

    def test_double_quoted_escapes(self):
        y = 'a: "a\\nb\\t\\\\c\\u0041"\n'
        r = parse(y)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0]["a"], "a\nb\t\\cA")
        self.assertEqual(decode_double_quoted('say \\"hi\\"'), 'say "hi"')
        self.assertEqual(decode_double_quoted("a\\/b\\0"), "a/b\0")

    def test_resolve_plain_directly(self):
        self.assertEqual(resolve_plain("yes"), "yes")
        self.assertEqual(resolve_plain("ON"), "ON")
        self.assertEqual(resolve_plain("0o10"), 8)
        self.assertEqual(resolve_plain("010"), 10)
        with self.assertRaises(YamlParseError) as ctx:
            resolve_plain(".NaN")
        self.assertEqual(ctx.exception.code, "NON_FINITE_FLOAT")


class LexicalAndIndentationTest(unittest.TestCase):
    def test_leading_tab_indentation_rejected_block_map(self):
        self.assertEqual(error_code("root:\n\tchild: 1\n"), "TAB_INDENTATION")

    def test_leading_tab_indentation_rejected_nested(self):
        y = "a:\n  b: 1\n\tc: 2\n"
        self.assertEqual(error_code(y), "TAB_INDENTATION")

    def test_duplicate_block_key_rejected(self):
        self.assertEqual(error_code("a: 1\na: 2\n"), "DUPLICATE_KEY")
        self.assertEqual(error_code("a:\n  b: 1\n  b: 2\n"), "DUPLICATE_KEY")

    def test_duplicate_flow_key_rejected(self):
        self.assertEqual(error_code("{a: 1, a: 2}\n"), "DUPLICATE_KEY")
        self.assertEqual(error_code("a: {x: 1, x: 2}\n"), "DUPLICATE_KEY")
        self.assertEqual(error_code('{"k": 1, "k": 2}\n'), "DUPLICATE_KEY")

    def test_misaligned_siblings_rejected(self):
        self.assertEqual(error_code("a:\n  b: 1\n c: 2\n"), "INVALID_INDENTATION")

    def test_unclosed_flow_and_quote_are_syntax_errors(self):
        self.assertEqual(error_code("a: [1, 2\n"), "SYNTAX_ERROR")
        self.assertEqual(error_code("a: {b: 1\n"), "SYNTAX_ERROR")
        self.assertEqual(error_code('a: "abc\n'), "SYNTAX_ERROR")
        self.assertEqual(error_code("a: [1, 2]]\n"), "SYNTAX_ERROR")

    def test_comment_rules(self):
        r = parse("a: 1#not-a-comment\nb: 2 # real comment\n# full line\nc: yes#x\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0], {
            "a": "1#not-a-comment", "b": 2, "c": "yes#x",
        })

    def test_spaces_only_indentation_is_fine(self):
        r = parse("a:\n    b:\n        c: 1\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [{"a": {"b": {"c": 1}}}])


class BlockScalarTest(unittest.TestCase):
    def test_strict_fixture_block_scalars(self):
        y = (
            "note: |-\n"
            "  line one\n"
            "  line two\n"
            "summary: >\n"
            "  alpha\n"
            "  beta\n"
            "\n"
            "  gamma\n"
        )
        r = parse(y)
        self.assertTrue(r["ok"], r)
        doc = r["documents"][0]
        self.assertEqual(doc["note"], "line one\nline two")
        self.assertEqual(doc["summary"], "alpha beta\ngamma\n")

    def test_folding_chomping_and_indent_matrix(self):
        cases = [
            ("|", ["    a", "    b"], "a\nb\n"),
            ("|-", ["    a", "    b"], "a\nb"),
            ("|+", ["    a", "    b", "", ""], "a\nb\n\n\n"),
            (">", ["    a", "    b"], "a b\n"),
            (">-", ["    a", "    b"], "a b"),
            (">+", ["    a", "    b", "", ""], "a b\n\n\n"),
            (">", ["    alpha", "    beta", "", "    gamma"], "alpha beta\ngamma\n"),
            (">", ["    a", "    b", "", "", "    c"], "a b\n\nc\n"),
            (">", ["    a", "      b", "    c"], "a\n  b\nc\n"),
            ("|", ["    a", "", "    b"], "a\n\nb\n"),
            ("|", ["    a", "    b", "", ""], "a\nb\n"),
            ("|+", ["    a", "    b", ""], "a\nb\n\n"),
            ("|2", ["  a", "  b"], "a\nb\n"),
            ("|2-", ["  a", "  b"], "a\nb"),
            ("|-2", ["  a", "  b"], "a\nb"),
            (">2", ["  a", "  b"], "a b\n"),
            ("|", [], ""),
            (">-", [], ""),
        ]
        for header, physical_lines, expected in cases:
            y = "v: " + header + "\n" + "".join(line + "\n" for line in physical_lines)
            r = parse(y)
            self.assertTrue(r["ok"], (header, physical_lines, r))
            self.assertEqual(r["documents"][0]["v"], expected, (header, physical_lines))

    def test_block_scalar_in_sequence_item(self):
        r = parse("- |\n  a\n  b\n- >\n  c\n  d\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [["a\nb\n", "c d\n"]])

    def test_hash_lines_inside_block_scalar_are_content(self):
        y = "v: |\n    # not a comment\n    x\n"
        r = parse(y)
        self.assertEqual(r["documents"][0]["v"], "# not a comment\nx\n")


class FlowCollectionTest(unittest.TestCase):
    def test_nested_and_empty_flow(self):
        r = parse("a: []\nb: {}\nc: [{}, []]\nd: [1, [2, 3], {k: v}]\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0], {
            "a": [], "b": {}, "c": [{}, []],
            "d": [1, [2, 3], {"k": "v"}],
        })

    def test_flow_with_quoted_and_null(self):
        r = parse('second: [1, {k: "true"}, ~]\n')
        self.assertEqual(r["documents"], [{"second": [1, {"k": "true"}, None]}])

    def test_trailing_comma_in_flow(self):
        r = parse("[1, 2,]\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [[1, 2]])


class AnchorMergeAndSafetyTest(unittest.TestCase):
    def test_anchor_alias_basic(self):
        y = "a: &a\n  x: [1, 2]\nb: *a\nc: [*a, *a]\n"
        r = parse(y)
        self.assertTrue(r["ok"], r)
        doc = r["documents"][0]
        self.assertEqual(doc["a"], {"x": [1, 2]})
        self.assertEqual(doc["b"], {"x": [1, 2]})
        self.assertEqual(doc["c"], [{"x": [1, 2]}, {"x": [1, 2]}])

    def test_merge_explicit_key_wins(self):
        y = (
            "defaults: &def\n"
            "  region: no\n"
            "  retry: yes\n"
            "  mode: on\n"
            "service:\n"
            "  <<: *def\n"
            "  retry: false\n"
            "  note: |-\n"
            "    line one\n"
            "    line two\n"
        )
        r = parse(y)
        self.assertTrue(r["ok"], r)
        service = r["documents"][0]["service"]
        self.assertEqual(service["region"], "no")
        self.assertEqual(service["mode"], "on")
        self.assertEqual(service["retry"], False)  # explicit override of merged "yes"
        self.assertEqual(service["note"], "line one\nline two")

    def test_merge_list_precedence_earlier_wins(self):
        y = "m:\n  <<: [*b, {y: 5, w: 6}]\n"
        # define b first
        y = "b: &b\n  x: 1\n  y: 2\n" + y
        r = parse(y)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0]["m"], {"x": 1, "y": 2, "w": 6})

    def test_merge_inline_mapping(self):
        r = parse("m:\n  <<: {x: 7, q: 8}\n  x: 100\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0]["m"], {"x": 100, "q": 8})

    def test_invalid_merge_values(self):
        self.assertEqual(error_code("a: &a 1\nm:\n  <<: *a\n"), "INVALID_MERGE")
        self.assertEqual(error_code("m:\n  <<: [1, 2]\n"), "INVALID_MERGE")
        self.assertEqual(error_code('m:\n  <<: hello\n'), "INVALID_MERGE")
        self.assertEqual(error_code("m:\n  <<: [*a, 3]\na: &a {}\n"), "INVALID_MERGE")

    def test_undefined_alias(self):
        self.assertEqual(error_code("a: *missing\n"), "UNDEFINED_ALIAS")

    def test_direct_cycle_rejected(self):
        self.assertEqual(error_code("a: &a [*a]\n"), "ALIAS_CYCLE")

    def test_indirect_cycle_rejected(self):
        y = "a: &a [*b]\nb: &b [*a]\n"
        self.assertEqual(error_code(y), "ALIAS_CYCLE")

    def test_exponential_expansion_bomb_limited(self):
        y = (
            "a: &a\n  x: [1, 2]\n"
            "b: &b [*a, *a]\n"
            "c: &c [*b, *b]\n"
            "d: &d [*c, *c]\n"
            "e: [*d, *d]\n"
        )
        code = error_code(y, max_expanded_nodes=20)
        self.assertEqual(code, "ALIAS_EXPANSION_LIMIT")
        # With the default budget the DAG expands to the full nested value.
        r = parse(y)
        self.assertTrue(r["ok"], r)
        doc = r["documents"][0]
        self.assertEqual(doc["e"][0][0][0][0], {"x": [1, 2]})

    def test_anchor_on_scalar(self):
        r = parse("a: &s hello\nb: *s\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"][0], {"a": "hello", "b": "hello"})


class MultiDocumentTest(unittest.TestCase):
    def test_explicit_documents_and_end_marker(self):
        y = "---\na: 1\n---\nb: 2\n...\n"
        r = parse(y)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [{"a": 1}, {"b": 2}])

    def test_empty_and_comment_only_segments_ignored(self):
        y = "---\n# just a comment\n---\n   \n---\na: 1\n...\n"
        r = parse(y)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [{"a": 1}])

    def test_anchor_scope_isolated_per_document(self):
        y = "---\na: &a 1\n---\nb: *a\n"
        self.assertEqual(error_code(y), "UNDEFINED_ALIAS")

    def test_anchor_name_can_be_reused_in_next_document(self):
        y = "---\na: &a 1\n---\na: &a 2\nb: *a\n"
        r = parse(y)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["documents"], [{"a": 1}, {"a": 2, "b": 2}])

    def test_strict_fixture_stream_shape(self):
        y = (
            "---\n"
            "defaults: &def\n"
            "  region: no\n"
            "  retry: yes\n"
            "  mode: on\n"
            "  octal: 0o10\n"
            "  dec: 010\n"
            "service:\n"
            "  <<: *def\n"
            "  retry: false\n"
            "  note: |-\n"
            "    line one\n"
            "    line two\n"
            "  summary: >\n"
            "    alpha\n"
            "    beta\n"
            "\n"
            "    gamma\n"
            "---\n"
            'second: [1, {k: "true"}, ~]\n'
            "...\n"
        )
        r = parse(y)
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["documents"]), 2)
        d1, d2 = r["documents"]
        self.assertEqual(d1["defaults"], {
            "region": "no", "retry": "yes", "mode": "on",
            "octal": 8, "dec": 10,
        })
        self.assertEqual(d1["service"]["retry"], False)
        self.assertEqual(d1["service"]["summary"], "alpha beta\ngamma\n")
        self.assertEqual(d2, {"second": [1, {"k": "true"}, None]})


class FixtureAndCaseSchemaTest(unittest.TestCase):
    def test_strict_yaml12_fixture_report(self):
        data = json.loads((FIXTURES / "strict_yaml12.json").read_text(encoding="utf-8"))
        report = evaluate_case(data, default_name="strict_yaml12")
        self.assertTrue(report["valid"], report)
        results = report["results"]
        self.assertEqual(len(results), 4)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(len(results[0]["documents"]), 2)
        self.assertEqual(results[1]["error_code"], "ALIAS_EXPANSION_LIMIT")
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[2]["error_code"], "DUPLICATE_KEY")
        self.assertEqual(results[3]["error_code"], "TAB_INDENTATION")

    def test_basic_yaml_fixture_report(self):
        data = json.loads((FIXTURES / "basic_yaml.json").read_text(encoding="utf-8"))
        report = evaluate_case(data)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["results"][0]["documents"],
                         [{"service": "api", "port": 8080, "enabled": True}])

    def test_invalid_case_schema(self):
        bad_cases = [
            {},
            {"operations": "nope"},
            {"operations": [{"op": "unknown"}]},
            {"operations": [{"op": "parse_stream", "yaml": 123}]},
            {"operations": [{"op": "parse_stream", "yaml": "a: 1",
                             "max_expanded_nodes": True}]},
            {"operations": [{"op": "parse_stream", "yaml": "a: 1",
                             "max_expanded_nodes": 0}]},
            {"operations": [{"op": "parse_stream", "yaml": "a: 1",
                             "max_expanded_nodes": -3}]},
            {"operations": [{"op": "parse_stream", "yaml": "a: 1",
                             "max_expanded_nodes": 1.5}]},
        ]
        for case in bad_cases:
            report = evaluate_case(case)
            self.assertFalse(report["valid"], case)
            self.assertEqual(report["results"], [])

    def test_parse_stream_validates_arguments(self):
        with self.assertRaises(YamlSchemaError):
            parse_yaml_stream(123)
        with self.assertRaises(YamlSchemaError):
            parse_yaml_stream("a: 1", max_expanded_nodes=True)
        with self.assertRaises(YamlSchemaError):
            parse_yaml_stream("a: 1", max_expanded_nodes=0)

    def test_error_types_exported(self):
        self.assertTrue(issubclass(YamlParseError, ValueError))
        self.assertTrue(issubclass(YamlSchemaError, ValueError))


if __name__ == "__main__":
    unittest.main()

