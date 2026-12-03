"""Unit tests for the gqlguard GraphQL guard.

Covers the boundary scenarios from README.md:

* lexical rules (comments, commas, BOM, punctuators, strict numbers,
  string escapes / surrogate pairs, block-string indent stripping);
* recursive-descent syntax (operations, variables, aliases, nested
  lists/objects/enums, fragments, inline fragments, duplicate keys);
* operation selection validation;
* fragment graph validation (duplicates, undefined spreads, direct and
  indirect cycles including directive-guarded ones, unused fragments);
* static @skip/@include pruning with variable/default resolution and
  INVALID_DIRECTIVE_ARG;
* depth/complexity with introspection ignoring, cost table, multiplier
  arguments and the recursive ``base + mult * child_cost`` model;
* case schema validation and the CLI entry point;
* regression locks for fixtures/basic_queries.json and
  fixtures/strict_guard.json.
"""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gqlguard import (  # noqa: E402
    GraphQLSyntaxError,
    GuardError,
    analyze_query,
    evaluate_case,
    parse_document,
    tokenize,
)
from gqlguard.analyzer import normalize_policy  # noqa: E402
import gql_check  # noqa: E402

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def analyze(document, **kwargs):
    return analyze_query(document, **kwargs)


# ---------------------------------------------------------------------------
# Existing baseline tests (kept verbatim in intent)
# ---------------------------------------------------------------------------


class BasicGqlGuardTest(unittest.TestCase):
    def test_basic_query_depth_and_complexity(self):
        case = load_fixture("basic_queries.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["allowed"])
        self.assertEqual(r0["depth"], 2)
        self.assertEqual(r0["complexity"], 3)
        self.assertEqual(
            r0["resolved_fields"], ["user", "user.id", "user.name"]
        )

    def test_basic_fragment_spread(self):
        case = load_fixture("basic_queries.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["allowed"])
        self.assertEqual(r1["used_fragments"], ["UserCore"])
        self.assertEqual(r1["depth"], 2)


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------


class LexerTest(unittest.TestCase):
    def test_comments_commas_and_whitespace_are_ignored(self):
        tokens = tokenize("# a comment, with commas\n{ a, b , c }")
        values = [(t["kind"], t["value"]) for t in tokens]
        self.assertNotIn(("COMMENT", "# a comment, with commas"), values)
        self.assertNotIn(("PUNCT", ","), values)
        self.assertEqual(
            [v for k, v in values if k == "NAME"], ["a", "b", "c"]
        )
        self.assertEqual(tokens[-1]["kind"], "EOF")

    def test_bom_and_crlf_whitespace(self):
        tokens = tokenize("﻿\r\n\t{ a }\r\n")
        self.assertEqual(tokens[0], {"kind": "PUNCT", "value": "{"})
        self.assertEqual(
            [t["value"] for t in tokens if t["kind"] == "NAME"], ["a"]
        )

    def test_all_punctuators_including_ampersand_and_pipe(self):
        tokens = tokenize("! $ & ( ) ... : = @ [ ] { | }")
        puncts = [t["value"] for t in tokens if t["kind"] == "PUNCT"]
        for expected in ["!", "$", "&", "(", ")", "...", ":", "=", "@",
                        "[", "]", "{", "|", "}"]:
            self.assertIn(expected, puncts)

    def test_single_dot_and_double_dot_are_errors(self):
        for bad in ("a.b", "..", "."):
            with self.assertRaises(GraphQLSyntaxError):
                tokenize(bad)

    def test_names(self):
        tokens = tokenize("_foo Bar1 _")
        names = [t["value"] for t in tokens if t["kind"] == "NAME"]
        self.assertEqual(names, ["_foo", "Bar1", "_"])

    def test_number_forms(self):
        nums = {
            "0": ("INT", 0),
            "-7": ("INT", -7),
            "123": ("INT", 123),
            "1.5": ("FLOAT", 1.5),
            "1.0": ("FLOAT", 1.0),
            "1e3": ("FLOAT", 1000.0),
            "1.5e-2": ("FLOAT", 0.015),
            "-2.5E+1": ("FLOAT", -25.0),
        }
        for text, (kind, value) in nums.items():
            token = tokenize(text)[0]
            self.assertEqual(token["kind"], kind, text)
            self.assertEqual(token["value"], value, text)

    def test_invalid_number_forms_rejected(self):
        for bad in ("01", "-01", "1.", ".5", "1e", "1e+", "123abc",
                    "1.2.3", "+1", "00"):
            with self.assertRaises(GraphQLSyntaxError, msg=bad):
                tokenize(bad)

    def test_string_escapes_and_surrogate_pairs(self):
        # Raw Python strings keep the backslash escapes literal for the lexer.
        source = r'"a\nb\t\r\"\\\/\b\fA"'
        token = tokenize(source)[0]
        self.assertEqual(token["value"], "a\nb\t\r\"\\/\b\fA")
        emoji = tokenize(r'"😀"')[0]
        self.assertEqual(emoji["value"], "\U0001F600")

    def test_string_with_raw_line_break_or_bad_escape_rejected(self):
        with self.assertRaises(GraphQLSyntaxError):
            tokenize('"unterminated\n"')
        with self.assertRaises(GraphQLSyntaxError):
            tokenize('"bad\\q escape"')
        with self.assertRaises(GraphQLSyntaxError):
            tokenize('"\\u12"')

    def test_block_string_dedent_follows_readme_rule(self):
        body = '"""\n      hello\n        world\n    """'
        doc = "query Q { f(note: " + body + ") }"
        tokens = [t for t in tokenize(doc) if t["kind"] == "STRING"]
        # The block string is the only STRING token in this document; the
        # common indent counted from line 2 (6 spaces) is stripped from
        # lines 2+, leaving the extra 2 spaces on the second content line.
        self.assertEqual(len(tokens), 1)
        self.assertEqual(tokens[0]["value"], "hello\n  world")
        # The same normalized value reaches the parsed argument node.
        field = parse_document(doc)["definitions"][0]["selection_set"][0]
        self.assertEqual(field["arguments"]["note"]["value"],
                         "hello\n  world")

    def test_block_string_crlf_and_blank_lines(self):
        self.assertEqual(
            tokenize('"""\r\n  a\r\n    b\r\n"""')[0]["value"],
            "a\n  b",
        )
        self.assertEqual(
            tokenize('"""\n\n  a\n\n    b\n"""')[0]["value"],
            "a\n\n  b",
        )
        self.assertEqual(tokenize('"""single line"""')[0]["value"],
                         "single line")

    def test_block_string_escaped_triple_quote(self):
        doc = '"""say \\"""hi"""'
        self.assertEqual(tokenize(doc)[0]["value"], 'say """hi')

    def test_tokenize_requires_string(self):
        with self.assertRaises(GraphQLSyntaxError):
            tokenize(123)


# ---------------------------------------------------------------------------
# Parser / AST
# ---------------------------------------------------------------------------


class ParserTest(unittest.TestCase):
    def test_shorthand_is_anonymous_query(self):
        ast = parse_document("{ a b }")
        op = ast["definitions"][0]
        self.assertEqual(op["kind"], "OperationDefinition")
        self.assertEqual(op["operation"], "query")
        self.assertIsNone(op["name"])
        self.assertEqual([f["name"] for f in op["selection_set"]], ["a", "b"])

    def test_explicit_operation_types_and_names(self):
        ast = parse_document(
            "query Q1 { a } mutation M1 { b } subscription S1 { c }"
        )
        ops = [(d["operation"], d["name"])
               for d in ast["definitions"]
               if d["kind"] == "OperationDefinition"]
        self.assertEqual(
            ops, [("query", "Q1"), ("mutation", "M1"),
                  ("subscription", "S1")]
        )

    def test_variable_definitions_types_and_defaults(self):
        doc = (
            "query Q($tag: Tag = HOT, $n: Int = 5, $list: [String!]!) "
            "{ f(tag: $tag, n: $n) }"
        )
        variables = parse_document(doc)["definitions"][0]["variables"]
        self.assertEqual(
            [(v["name"], v["type"]) for v in variables],
            [("tag", "Tag"), ("n", "Int"), ("list", "[String!]!")],
        )
        self.assertEqual(variables[0]["default"],
                         {"kind": "enum", "value": "HOT"})
        self.assertEqual(variables[1]["default"],
                         {"kind": "int", "value": 5})

    def test_duplicate_variable_name_is_syntax_error(self):
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("query Q($x: Int, $x: String) { a }")

    def test_variable_forbidden_in_default_value(self):
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("query Q($x: Int = $y) { a }")

    def test_empty_selection_set_is_syntax_error(self):
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("{ }")
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("query Q { a { } }")

    def test_alias_and_nested_value_arguments(self):
        doc = (
            "{ myAlias: field(first: 2, list: [1, {k: \"v\", "
            "b: true, n: null, e: ENUM}], ratio: 1.5) { id } }"
        )
        field = parse_document(doc)["definitions"][0]["selection_set"][0]
        self.assertEqual(field["alias"], "myAlias")
        self.assertEqual(field["name"], "field")
        args = field["arguments"]
        self.assertEqual(args["first"], {"kind": "int", "value": 2})
        self.assertEqual(args["ratio"], {"kind": "float", "value": 1.5})
        list_node = args["list"]
        self.assertEqual(list_node["kind"], "list")
        self.assertEqual(list_node["value"][0], {"kind": "int", "value": 1})
        obj = list_node["value"][1]["value"]
        self.assertEqual(obj["k"], {"kind": "string", "value": "v"})
        self.assertEqual(obj["b"], {"kind": "bool", "value": True})
        self.assertEqual(obj["n"], {"kind": "null", "value": None})
        self.assertEqual(obj["e"], {"kind": "enum", "value": "ENUM"})
        self.assertEqual(
            [s["name"] for s in field["selection_set"]], ["id"]
        )

    def test_duplicate_argument_and_object_key_are_errors(self):
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("{ f(a: 1, a: 2) }")
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("{ f(o: {a: 1, a: 2}) }")

    def test_fragment_spread_and_inline_fragments(self):
        doc = (
            "query Q { a ...F ... on User { id } "
            "... on Post @skip(if: true) { title } ... { __typename } } "
            "fragment F on Query { b }"
        )
        selections = parse_document(doc)["definitions"][0]["selection_set"]
        kinds = [(s["kind"], s.get("name"), s.get("type_condition"))
                 for s in selections]
        self.assertIn(("FragmentSpread", "F", None), kinds)
        self.assertIn(("InlineFragment", None, "User"), kinds)
        post_inline = next(
            s for s in selections
            if s["kind"] == "InlineFragment" and s["type_condition"] == "Post"
        )
        self.assertEqual(post_inline["directives"][0]["name"], "skip")
        no_type = next(
            s for s in selections
            if s["kind"] == "InlineFragment" and s["type_condition"] is None
        )
        self.assertEqual(no_type["selection_set"][0]["name"], "__typename")

    def test_fragment_named_on_is_rejected(self):
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("fragment on on Query { x }")

    def test_document_without_definitions_is_error(self):
        with self.assertRaises(GraphQLSyntaxError):
            parse_document("# only a comment\n")

    def test_parse_op_returns_normalized_headers_and_args(self):
        report = evaluate_case(load_fixture("strict_guard.json"))
        self.assertTrue(report["valid"], report.get("error"))
        parsed = report["results"][0]
        self.assertEqual(parsed["op"], "parse")
        self.assertTrue(parsed["ok"], parsed["error"])
        op_header = parsed["operations"][0]
        self.assertEqual(op_header["type"], "query")
        self.assertEqual(op_header["name"], "ParseDemo")
        self.assertEqual(
            [(v["name"], v["type"]) for v in op_header["variables"]],
            [("tag", "Tag"), ("n", "Int")],
        )
        record = parsed["extracted_args"][0]
        self.assertEqual(record["path"], "top")
        self.assertEqual(record["alias"], "top")
        self.assertEqual(record["field"], "feed")
        self.assertEqual(
            record["arguments"]["note"]["value"], "hello\n  world"
        )
        flt = record["arguments"]["filter"]["value"]
        self.assertEqual(flt["tags"]["value"][0]["value"], "tag")
        self.assertEqual(flt["tags"]["value"][1]["value"], "NEW")
        self.assertEqual(flt["ratio"]["value"], 15.0)
        self.assertTrue(flt["active"]["value"])
        self.assertIsNone(flt["extra"]["value"])

    def test_parse_syntax_error_is_result_level(self):
        report = evaluate_case(
            {"operations": [{"op": "parse", "document": "{ a {"}]}
        )
        self.assertTrue(report["valid"])
        item = report["results"][0]
        self.assertFalse(item["ok"])
        self.assertTrue(item["error"])
        self.assertEqual(item["operations"], [])


# ---------------------------------------------------------------------------
# Operation selection
# ---------------------------------------------------------------------------


class OperationSelectionTest(unittest.TestCase):
    def test_single_anonymous_operation_selected(self):
        r = analyze("{ a }")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["operation"], {"type": "query", "name": None})
        self.assertEqual(r["depth"], 1)

    def test_multiple_operations_require_name(self):
        r = analyze("query A { a } query B { b }")
        self.assertFalse(r["allowed"])
        self.assertEqual(r["errors"], ["OPERATION_NAME_REQUIRED"])
        self.assertIsNone(r["operation"])
        self.assertIsNone(r["depth"])

    def test_operation_name_selection_and_unknown(self):
        doc = "query A { a } query B { b }"
        r = analyze(doc, operation_name="B")
        self.assertTrue(r["allowed"], r["errors"])
        self.assertEqual(r["operation"]["name"], "B")
        self.assertEqual(r["resolved_fields"], ["b"])
        unknown = analyze(doc, operation_name="Z")
        self.assertEqual(unknown["errors"], ["UNKNOWN_OPERATION"])
        self.assertIsNone(unknown["operation"])

    def test_anonymous_not_alone(self):
        doc = "{ a } query B { b }"
        r_no_name = analyze(doc)
        self.assertIn("ANONYMOUS_NOT_ALONE", r_no_name["errors"])
        self.assertIn("OPERATION_NAME_REQUIRED", r_no_name["errors"])
        r_named = analyze(doc, operation_name="B")
        self.assertIn("ANONYMOUS_NOT_ALONE", r_named["errors"])
        self.assertEqual(r_named["resolved_fields"], ["b"])

    def test_duplicate_operation_names(self):
        doc = "query A { a } query A { b }"
        r = analyze(doc, operation_name="A")
        self.assertIn("DUPLICATE_OPERATION", r["errors"])
        self.assertEqual(r["resolved_fields"], ["a"])

    def test_syntax_error_result(self):
        r = analyze("query Q { a {")
        self.assertEqual(r["errors"], ["SYNTAX_ERROR"])
        self.assertFalse(r["allowed"])
        self.assertIsNone(r["complexity"])
        self.assertEqual(r["resolved_fields"], [])

    def test_no_operation(self):
        r = analyze("fragment F on User { id }")
        self.assertEqual(r["errors"], ["NO_OPERATION"])
        self.assertIsNone(r["operation"])

    def test_non_string_document_raises_guard_error(self):
        with self.assertRaises(GuardError):
            analyze(123)


# ---------------------------------------------------------------------------
# Fragment validation and cycle-proof expansion
# ---------------------------------------------------------------------------


class FragmentValidationTest(unittest.TestCase):
    def test_direct_self_cycle(self):
        r = analyze("query Q { ...A } fragment A on Q { ...A }")
        self.assertIn("FRAGMENT_CYCLE", r["errors"])
        self.assertFalse(r["allowed"])
        # Expansion terminates and records the fragment it entered.
        self.assertEqual(r["used_fragments"], ["A"])

    def test_indirect_cycle_a_b_a(self):
        doc = (
            "query Cyclic { ...A } fragment A on Query { ...B } "
            "fragment B on Query { ...A }"
        )
        r = analyze(doc)
        self.assertEqual(r["errors"], ["FRAGMENT_CYCLE"])
        self.assertEqual(r["used_fragments"], ["A", "B"])
        self.assertEqual(r["depth"], 0)
        self.assertEqual(r["complexity"], 0)

    def test_cycle_still_detected_when_guarded_by_skip(self):
        doc = (
            "query Q { ...A } fragment A on Q { ...B } "
            "fragment B on Q { ...A @skip(if: true) }"
        )
        r = analyze(doc)
        self.assertIn("FRAGMENT_CYCLE", r["errors"])
        self.assertFalse(r["allowed"])

    def test_undefined_fragment(self):
        r = analyze("query Q { ...Missing }")
        self.assertEqual(r["errors"], ["UNDEFINED_FRAGMENT"])
        self.assertEqual(r["resolved_fields"], [])

    def test_duplicate_fragment_names(self):
        r = analyze(
            "query Q { ...A } fragment A on Q { x } "
            "fragment A on Q { y }"
        )
        self.assertIn("DUPLICATE_FRAGMENT", r["errors"])
        self.assertEqual(r["used_fragments"], ["A"])

    def test_unused_fragments_listed_sorted(self):
        r = analyze(
            "query Q { a } fragment Z on Q { z } fragment A on Q { a2 }"
        )
        self.assertEqual(r["unused_fragments"], ["A", "Z"])
        self.assertIn("UNUSED_FRAGMENT", r["errors"])

    def test_reachable_fragment_is_not_unused(self):
        r = analyze(
            "query Q { user { ...UserCore } } "
            "fragment UserCore on User { id email }"
        )
        self.assertEqual(r["unused_fragments"], [])
        self.assertEqual(r["used_fragments"], ["UserCore"])
        self.assertEqual(
            r["resolved_fields"],
            ["user", "user.id", "user.email"],
        )
        self.assertEqual(r["depth"], 2)

    def test_diamond_fragment_expands_per_occurrence(self):
        doc = (
            "query Q { a { ...F } b { ...F } } "
            "fragment F on Q { x }"
        )
        r = analyze(doc)
        self.assertEqual(r["errors"], [])
        self.assertEqual(
            r["resolved_fields"],
            ["a", "a.x", "b", "b.x"],
        )
        # Every retained field contributes its base cost once per expansion:
        # a(1) + a.x(1) + b(1) + b.x(1) = 4.
        self.assertEqual(r["complexity"], 4)
        self.assertEqual(r["used_fragments"], ["F"])


# ---------------------------------------------------------------------------
# Directive pruning
# ---------------------------------------------------------------------------


class DirectivePruningTest(unittest.TestCase):
    def test_skip_true_prunes_field_and_subtree(self):
        r = analyze(
            "query Q { kept @skip(if: true) { secret } visible { id } }"
        )
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["resolved_fields"], ["visible", "visible.id"])
        self.assertEqual(r["depth"], 2)
        self.assertEqual(r["complexity"], 2)

    def test_skip_false_retains(self):
        r = analyze("query Q { a @skip(if: false) { x } }")
        self.assertEqual(r["resolved_fields"], ["a", "a.x"])
        self.assertTrue(r["allowed"])

    def test_include_true_and_false(self):
        r = analyze(
            "query Q { yes @include(if: true) { id } "
            "no @include(if: false) { secret } }"
        )
        self.assertEqual(r["resolved_fields"], ["yes", "yes.id"])
        self.assertEqual(r["complexity"], 2)

    def test_variable_driven_directive_runtime_and_default(self):
        doc = (
            "query Q($inc: Boolean = false) { "
            "audit @include(if: $inc) { raw { detail } } "
            "open @include(if: $on) { id } }"
        )
        # Default false prunes audit; runtime variable true retains open.
        r = analyze(doc, variables={"on": True})
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["resolved_fields"], ["open", "open.id"])
        # Without the runtime variable the undefaulted $on is unresolvable.
        r2 = analyze(doc)
        self.assertIn("INVALID_DIRECTIVE_ARG", r2["errors"])

    def test_invalid_directive_arguments(self):
        cases = [
            "query Q { a @skip { x } }",            # missing if
            "query Q { a @skip(unless: true) { x } }",  # unknown arg
            "query Q { a @skip(if: 1) { x } }",     # non-bool literal
            "query Q { a @skip(if: \"yes\") { x } }",
            "query Q($b: Boolean) { a @include(if: $b) { x } }",  # missing
        ]
        for doc in cases:
            with self.subTest(doc=doc):
                r = analyze(doc)
                self.assertIn("INVALID_DIRECTIVE_ARG", r["errors"])
                self.assertFalse(r["allowed"])

    def test_duplicate_conditional_directive(self):
        r = analyze(
            "query Q { a @skip(if: true) @skip(if: false) { x } }"
        )
        self.assertIn("INVALID_DIRECTIVE_ARG", r["errors"])
        # The first valid skip(true) still cuts the subtree.
        self.assertEqual(r["resolved_fields"], [])

    def test_directives_on_spread_and_inline_fragment(self):
        doc = (
            "query Q { ...F @skip(if: true) "
            "... on User @include(if: false) { hidden } "
            "... on User { shown } } "
            "fragment F on Q { f }"
        )
        r = analyze(doc)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["resolved_fields"], ["shown"])
        # The skipped spread is excluded from used_fragments; F remains
        # syntactically reachable so it is not listed as unused.
        self.assertEqual(r["used_fragments"], [])
        self.assertEqual(r["unused_fragments"], [])

    def test_combined_skip_and_include(self):
        r = analyze(
            "query Q { a @skip(if: false) @include(if: true) { x } "
            "b @skip(if: false) @include(if: false) { y } }"
        )
        self.assertEqual(r["resolved_fields"], ["a", "a.x"])

    def test_unknown_directives_are_ignored(self):
        r = analyze(
            "query Q { a @deprecated(reason: \"old\") { id } }"
        )
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["resolved_fields"], ["a", "a.id"])


# ---------------------------------------------------------------------------
# Depth / complexity / cost
# ---------------------------------------------------------------------------


class DepthComplexityTest(unittest.TestCase):
    def test_readme_example_exact_report(self):
        r = analyze(
            "query GetUser { user { id name } }",
            policy={"max_depth": 4, "max_complexity": 20},
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["operation"], {"type": "query", "name": "GetUser"})
        self.assertEqual(r["depth"], 2)
        self.assertEqual(r["complexity"], 3)
        self.assertEqual(
            r["resolved_fields"], ["user", "user.id", "user.name"]
        )
        self.assertEqual(r["used_fragments"], [])
        self.assertEqual(r["unused_fragments"], [])

    def test_introspection_ignored_by_default(self):
        r = analyze("{ __typename user { id __schema { x } } }")
        self.assertEqual(
            r["resolved_fields"],
            ["__typename", "user", "user.id", "user.__schema"],
        )
        # __typename and the __schema subtree contribute zero; user/id cost 2.
        self.assertEqual(r["depth"], 2)
        self.assertEqual(r["complexity"], 2)

    def test_introspection_can_be_costed(self):
        r = analyze(
            "{ __typename }", policy={"ignore_introspection": False}
        )
        self.assertEqual(r["depth"], 1)
        self.assertEqual(r["complexity"], 1)
        self.assertEqual(r["resolved_fields"], ["__typename"])

    def test_all_ignored_fields_depth_zero(self):
        r = analyze("{ __typename __schema { queryType { name } } }")
        self.assertEqual(r["depth"], 0)
        self.assertEqual(r["complexity"], 0)

    def test_depth_limit_boundary(self):
        doc = "{ a { b { c } } }"  # depth 3
        self.assertTrue(
            analyze(doc, policy={"max_depth": 3})["allowed"]
        )
        r = analyze(doc, policy={"max_depth": 2})
        self.assertIn("MAX_DEPTH_EXCEEDED", r["errors"])
        self.assertFalse(r["allowed"])

    def test_complexity_limit_boundary(self):
        self.assertTrue(
            analyze("{ a }", policy={"max_complexity": 1})["allowed"]
        )
        r = analyze("{ a { b } }", policy={"max_complexity": 1})
        self.assertIn("MAX_COMPLEXITY_EXCEEDED", r["errors"])
        self.assertEqual(r["complexity"], 2)

    def test_cost_table_qualified_root_and_fragment_types(self):
        doc = "query P { user { ...U } } fragment U on User { id }"
        r = analyze(
            doc,
            policy={"field_costs": {"Query.user": 2, "User.id": 7}},
        )
        # user base 2 + child id cost 7 => 9
        self.assertEqual(r["complexity"], 9)
        self.assertEqual(r["depth"], 2)
        self.assertEqual(r["resolved_fields"], ["user", "user.id"])

    def test_cost_table_bare_fallback_under_nested_field(self):
        r = analyze(
            "{ a { b } }", policy={"field_costs": {"b": 5}}
        )
        # b sits under a plain nested field (parent type null): bare cost 5;
        # a costs base 1 + child 5 = 6.
        self.assertEqual(r["complexity"], 6)

    def test_cost_table_qualified_root_only(self):
        r = analyze(
            "{ a { b } }", policy={"field_costs": {"Query.a": 4}}
        )
        self.assertEqual(r["complexity"], 5)  # 4 + b(1)

    def test_mutation_root_uses_mutation_type(self):
        r = analyze(
            "mutation M { createUser { id } }",
            policy={"field_costs": {"Mutation.createUser": 5}},
        )
        self.assertEqual(r["operation"]["type"], "mutation")
        self.assertEqual(r["complexity"], 6)

    def test_multiplier_literal_product(self):
        r = analyze("{ a(first: 2, last: 3) { x y } }")
        # child cost = 2 (x, y); mult = 6; a = 1 + 6*2 = 13.
        self.assertEqual(r["complexity"], 13)
        self.assertEqual(r["errors"], [])

    def test_multiplier_variable_runtime_and_default(self):
        r = analyze(
            "query Q($n: Int) { a(first: $n) { x } }",
            variables={"n": 4},
        )
        self.assertEqual(r["complexity"], 5)  # 1 + 4*1
        r2 = analyze("query Q($n: Int = 3) { a(first: $n) { x } }")
        self.assertEqual(r2["complexity"], 4)  # default 3
        r3 = analyze("query Q($n: Int) { a(first: $n) { x } }")
        self.assertEqual(r3["complexity"], 2)  # unprovided -> factor 1
        self.assertEqual(r3["errors"], [])

    def test_multiplier_null_and_zero_factors(self):
        r = analyze("{ a(first: null) { x } }")
        self.assertEqual(r["complexity"], 2)  # null -> factor 1
        r0 = analyze("{ a(first: 0) { x } }")
        self.assertEqual(r0["complexity"], 1)  # base 1 + 0 * child
        self.assertEqual(r0["errors"], [])

    def test_multiplier_validated_on_leaf(self):
        r = analyze("{ a(first: 5) }")
        self.assertEqual(r["complexity"], 1)
        self.assertEqual(r["errors"], [])
        bad = analyze("{ a(first: true) }")
        self.assertIn("INVALID_MULTIPLIER", bad["errors"])

    def test_invalid_multiplier_values(self):
        for value, variables in [
            (True, {"n": True}),
            (-2, {"n": -2}),
            (1.5, {"n": 1.5}),
            ("3", {"n": "3"}),
        ]:
            doc = "query Q($n: Int) { a(limit: $n) { x } }"
            r = analyze(doc, variables=variables)
            self.assertIn("INVALID_MULTIPLIER", r["errors"], value)
            self.assertFalse(r["allowed"])

    def test_custom_multiplier_args(self):
        r = analyze(
            "{ a(take: 3) { x } }", policy={"multiplier_args": ["take"]}
        )
        self.assertEqual(r["complexity"], 4)  # 1 + 3*1
        # Default multiplier args no longer apply to "first".
        r2 = analyze(
            "{ a(first: 10) { x } }", policy={"multiplier_args": ["take"]}
        )
        self.assertEqual(r2["complexity"], 2)  # first ignored -> factor 1

    def test_nested_multipliers_compose_recursively(self):
        r = analyze(
            "query Heavy($n: Int) { orders(first: $n) "
            "{ id items(limit: 5) { sku price } } }",
            variables={"n": 10},
            policy={"max_depth": 5, "max_complexity": 100},
        )
        self.assertEqual(r["depth"], 3)
        # items = 1 + 5*(1+1) = 11; orders child cost = 1 + 11 = 12;
        # orders = 1 + 10*12 = 121.
        self.assertEqual(r["complexity"], 121)
        self.assertEqual(r["errors"], ["MAX_COMPLEXITY_EXCEEDED"])
        self.assertEqual(
            r["resolved_fields"],
            ["orders", "orders.id", "orders.items",
             "orders.items.sku", "orders.items.price"],
        )

    def test_pruned_fixture_case_costs_with_defaults(self):
        doc = (
            "query Pruned($inc: Boolean = false, $lim: Int = 10) { "
            "feed: posts(limit: $lim) { id __typename "
            "... on Post { title } "
            "audit @include(if: $inc) { raw { detail } } "
            "legacy @skip(if: true) { code } } }"
        )
        r = analyze(
            doc,
            policy={
                "max_depth": 2,
                "max_complexity": 40,
                "ignore_introspection": True,
                "field_costs": {"Query.posts": 2, "Post.title": 2},
            },
        )
        self.assertTrue(r["allowed"], r["errors"])
        self.assertEqual(r["depth"], 2)
        # posts base 2; retained child cost id(1) + title(2) = 3;
        # limit factor 10 -> 2 + 10*3 = 32.
        self.assertEqual(r["complexity"], 32)
        self.assertEqual(
            r["resolved_fields"],
            ["feed", "feed.id", "feed.__typename", "feed.title"],
        )


# ---------------------------------------------------------------------------
# Case schema validation and CLI
# ---------------------------------------------------------------------------


class CaseSchemaAndCliTest(unittest.TestCase):
    def test_policy_strict_typing(self):
        invalid_policies = [
            {"max_depth": True},
            {"max_depth": 0},
            {"max_depth": -1},
            {"max_depth": 2.0},
            {"max_complexity": "3"},
            {"ignore_introspection": "true"},
            {"field_costs": [("a", 1)]},
            {"field_costs": {"a": -1}},
            {"field_costs": {"a": True}},
            {"field_costs": {1: 1}},
            {"multiplier_args": "first"},
            {"multiplier_args": [""]},
            {"multiplier_args": [1]},
            "not-a-dict",
        ]
        for policy in invalid_policies:
            with self.subTest(policy=policy):
                with self.assertRaises(GuardError):
                    normalize_policy(policy)
                report = evaluate_case(
                    {"operations": [
                        {"op": "analyze", "document": "{ a }",
                         "policy": policy}
                    ]}
                )
                self.assertFalse(report["valid"])
                self.assertTrue(report["error"])

    def test_valid_policy_defaults(self):
        pol = normalize_policy(None)
        self.assertIsNone(pol["max_depth"])
        self.assertIsNone(pol["max_complexity"])
        self.assertTrue(pol["ignore_introspection"])
        self.assertEqual(pol["field_costs"], {})
        self.assertEqual(pol["multiplier_args"],
                         ["first", "last", "limit"])
        # Explicit null bounds are accepted.
        pol2 = normalize_policy(
            {"max_depth": None, "max_complexity": None,
             "ignore_introspection": False}
        )
        self.assertFalse(pol2["ignore_introspection"])

    def test_invalid_variables(self):
        report = evaluate_case(
            {"operations": [
                {"op": "analyze", "document": "{ a }", "variables": []}
            ]}
        )
        self.assertFalse(report["valid"])
        with self.assertRaises(GuardError):
            analyze("{ a }", variables="nope")

    def test_case_schema_violations(self):
        bad_cases = [
            None,
            [],
            {"operations": {}},
            {"operations": "nope"},
            {"operations": ["not-an-object"]},
            {"operations": [{"op": "unknown", "document": "{a}"}]},
            {"operations": [{"op": "analyze", "document": 123}]},
            {"operations": [{"op": "parse"}]},
        ]
        for case in bad_cases:
            with self.subTest(case=case):
                report = evaluate_case(case)
                self.assertFalse(report["valid"])
                self.assertEqual(report["results"], [])

    def test_case_name_defaults_to_file_stem(self):
        report = evaluate_case(
            {"operations": [{"op": "analyze", "document": "{ a }"}]},
            default_name="my_file",
        )
        self.assertEqual(report["name"], "my_file")
        report2 = evaluate_case(
            {"name": "explicit",
             "operations": [{"op": "analyze", "document": "{ a }"}]},
            default_name="my_file",
        )
        self.assertEqual(report2["name"], "explicit")

    def test_strict_guard_fixture_regression(self):
        report = evaluate_case(load_fixture("strict_guard.json"))
        self.assertTrue(report["valid"], report.get("error"))
        results = report["results"]
        self.assertEqual(len(results), 7)

        parse_item = results[0]
        self.assertEqual(parse_item["op"], "parse")
        self.assertTrue(parse_item["ok"])

        by_index = results
        self.assertEqual(by_index[1]["errors"], ["OPERATION_NAME_REQUIRED"])
        self.assertIsNone(by_index[1]["operation"])

        r2 = by_index[2]
        self.assertTrue(r2["allowed"])
        self.assertEqual(r2["operation"], {"type": "query", "name": "A"})
        self.assertEqual(r2["depth"], 2)
        self.assertEqual(r2["complexity"], 3)
        self.assertEqual(r2["resolved_fields"],
                         ["viewer", "viewer.id", "viewer.name"])
        self.assertEqual(r2["used_fragments"], ["UserBase"])

        r3 = by_index[3]
        self.assertEqual(r3["errors"], ["FRAGMENT_CYCLE"])
        self.assertEqual(r3["used_fragments"], ["A", "B"])

        r4 = by_index[4]
        self.assertEqual(r4["errors"], ["UNUSED_FRAGMENT"])
        self.assertEqual(r4["unused_fragments"], ["Orphan"])
        self.assertEqual(r4["depth"], 2)
        self.assertEqual(r4["complexity"], 2)

        r5 = by_index[5]
        self.assertTrue(r5["allowed"], r5["errors"])
        self.assertEqual(r5["depth"], 2)
        self.assertEqual(r5["complexity"], 32)
        self.assertEqual(r5["resolved_fields"],
                         ["feed", "feed.id", "feed.__typename",
                          "feed.title"])

        r6 = by_index[6]
        self.assertEqual(r6["errors"], ["MAX_COMPLEXITY_EXCEEDED"])
        self.assertEqual(r6["depth"], 3)
        self.assertEqual(r6["complexity"], 121)

    def test_cli_main_no_arguments_returns_2(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = gql_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Usage", err.getvalue())

    def test_cli_main_runs_fixture_and_returns_0(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = gql_check.main([str(FIXTURES / "basic_queries.json")])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(len(payload), 1)
        self.assertTrue(payload[0]["valid"])
        self.assertEqual(len(payload[0]["results"]), 2)

    def test_cli_main_strict_fixture_returns_0(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = gql_check.main([str(FIXTURES / "strict_guard.json")])
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload[0]["name"], "strict_guard")
        self.assertEqual(len(payload[0]["results"]), 7)


if __name__ == "__main__":
    unittest.main()

