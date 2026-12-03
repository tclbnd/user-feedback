"""Unit tests for the RFC 9535 jpathq engine."""
import json
import unittest
from pathlib import Path

from jpathq import (
    JSONPathError,
    compile_jsonpath,
    evaluate_case,
    format_normalized_path,
    parse_jsonpath,
    query_jsonpath,
)

ROOT = Path(__file__).resolve().parent.parent


def _values(matches):
    return [m["value"] for m in matches]


def _paths(matches):
    return [m["path"] for m in matches]


class BasicJPathQTest(unittest.TestCase):
    def setUp(self):
        self.case = json.loads((ROOT / "fixtures/basic_queries.json").read_text(encoding="utf-8"))

    def test_basic_queries(self):
        rep = evaluate_case(self.case)
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["count"], 1)
        self.assertEqual(r0["matches"][0]["value"], "Alpha")
        self.assertEqual(r0["matches"][0]["path"], "$['store']['books'][0]['title']")

    def test_basic_slice_and_filter(self):
        rep = evaluate_case(self.case)
        self.assertTrue(rep["valid"])
        r1, r2 = rep["results"][1], rep["results"][2]
        self.assertEqual(_values(r1["matches"]), [10, 20])
        self.assertEqual([m["value"]["title"] for m in r2["matches"]], ["Beta"])


class StrictFixtureTest(unittest.TestCase):
    def setUp(self):
        self.case = json.loads((ROOT / "fixtures/strict_rfc9535.json").read_text(encoding="utf-8"))
        self.doc = self.case["document"]

    def _query(self, expr):
        return query_jsonpath(self.doc, expr)

    def test_fixture_case_is_valid(self):
        rep = evaluate_case(self.case)
        self.assertTrue(rep["valid"], rep["error"])
        self.assertEqual(len(rep["results"]), len(self.case["operations"]))

    # -- index / slice integer grammar --------------------------------------
    def test_leading_zeros_and_negative_zero_are_syntax_errors(self):
        for expr in ("$[01]", "$[-01]", "$[-0]", "$[+1]", "$.nums[01]", "$.nums[-0:2]"):
            with self.subTest(expr=expr):
                self.assertFalse(compile_jsonpath(expr)["valid_query"])
                with self.assertRaises(JSONPathError):
                    parse_jsonpath(expr)

    def test_plain_zero_and_negative_nonzero_parse(self):
        self.assertTrue(compile_jsonpath("$[0]")["valid_query"])
        self.assertTrue(compile_jsonpath("$.nums[-1]")["valid_query"])

    def test_integer_range_limits(self):
        self.assertTrue(compile_jsonpath("$[" + str(2 ** 53 - 1) + "]")["valid_query"])
        self.assertTrue(compile_jsonpath("$[" + str(-(2 ** 53) + 1) + "]")["valid_query"])
        self.assertFalse(compile_jsonpath("$[" + str(2 ** 53) + "]")["valid_query"])
        self.assertFalse(compile_jsonpath("$[" + str(-(2 ** 53)) + "]")["valid_query"])

    def test_slice_step_zero_returns_empty(self):
        self.assertEqual(self._query("$.nums[0:5:0]"), [])
        self.assertEqual(self._query("$.nums[::0]"), [])

    def test_slice_defaults_positive_step(self):
        self.assertEqual(_values(self._query("$.nums[1:3]")), [20, 30])
        self.assertEqual(_values(self._query("$.nums[:2]")), [10, 20])
        self.assertEqual(_values(self._query("$.nums[3:]")), [40, 50])
        self.assertEqual(_paths(self._query("$.nums[1:3]")),
                         ["$['nums'][1]", "$['nums'][2]"])

    def test_slice_negative_step_defaults_and_clamping(self):
        self.assertEqual(_values(self._query("$.nums[::-1]")), [50, 40, 30, 20, 10])
        self.assertEqual(_paths(self._query("$.nums[::-1]")),
                         ["$['nums'][4]", "$['nums'][3]", "$['nums'][2]",
                          "$['nums'][1]", "$['nums'][0]"])
        # Bounds normalize to -1 each and clamp to the negative range.
        self.assertEqual(_values(self._query("$.nums[10:-10:-2]")), [50, 30, 10])
        self.assertEqual(_paths(self._query("$.nums[10:-10:-2]")),
                         ["$['nums'][4]", "$['nums'][2]", "$['nums'][0]"])
        self.assertEqual(_values(self._query("$.nums[::-2]")), [50, 30, 10])
        self.assertEqual(_values(self._query("$.nums[0:5:-1]")), [])
        self.assertEqual(_values(self._query("$.nums[2::-1]")), [30, 20, 10])
        self.assertEqual(_values(self._query("$.nums[:2:-1]")), [50, 40])

    def test_negative_index_normalized_path(self):
        matches = self._query("$.nums[-1]")
        self.assertEqual(_values(matches), [50])
        self.assertEqual(_paths(matches), ["$['nums'][4]"])

    def test_index_and_slice_ignore_non_arrays(self):
        self.assertEqual(self._query("$.tree[0]"), [])
        self.assertEqual(self._query("$.tree[0:2]"), [])
        self.assertEqual(self._query("$.nums[99]"), [])
        self.assertEqual(self._query("$.nums[-99]"), [])

    # -- union / descendant ordering ----------------------------------------
    def test_union_preserves_left_to_right_order_and_duplicates(self):
        matches = self._query("$.nums[-1, 0, 1:3, -1]")
        self.assertEqual(_values(matches), [50, 10, 20, 30, 50])
        self.assertEqual(_paths(matches), [
            "$['nums'][4]", "$['nums'][0]", "$['nums'][1]",
            "$['nums'][2]", "$['nums'][4]",
        ])

    def test_descendant_is_pre_order_dfs(self):
        matches = self._query("$.tree..id")
        self.assertEqual(_values(matches), ["root", "a1", "a2", "b1", "b2"])
        self.assertEqual(_paths(matches), [
            "$['tree']['id']",
            "$['tree']['a']['id']",
            "$['tree']['a']['child']['id']",
            "$['tree']['b'][0]['id']",
            "$['tree']['b'][1]['id']",
        ])

    def test_descendant_bracket_union_order(self):
        matches = self._query("$.tree..[0, 'v']")
        self.assertEqual(_paths(matches), [
            "$['tree']['a']['v']",
            "$['tree']['a']['child']['v']",
            "$['tree']['b'][0]",
            "$['tree']['b'][0]['v']",
            "$['tree']['b'][1]['v']",
        ])

    def test_descendant_wildcard_and_bracket_name(self):
        matches = self._query("$.weird..['quote\"ok']")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["value"], 99)
        self.assertEqual(
            matches[0]["path"],
            "$['weird']['a\\'b']['ns\\\\k']['k\\n\\t\\u000b']['quote\"ok']",
        )

    def test_empty_union_and_trailing_comma_rejected(self):
        for expr in ("$[]", "$[1,]", "$[,1]", "$[1,,2]"):
            with self.subTest(expr=expr):
                self.assertFalse(compile_jsonpath(expr)["valid_query"])

    # -- filter: precedence and three-valued logic --------------------------
    def test_filter_precedence_not_and_or(self):
        items = [
            {"id": "a", "x": 1, "y": 0},
            {"id": "b", "x": 0, "y": 1},
            {"id": "c", "x": 0, "y": 0},
        ]
        ids = lambda expr: [m["value"]["id"] for m in query_jsonpath(items, expr)]
        # && binds tighter than ||
        self.assertEqual(ids("$[?@.x == 1 || @.y == 1 && @.x == 0]"), ["a", "b"])
        # parentheses change grouping
        self.assertEqual(ids("$[?(@.x == 1 || @.y == 1) && @.x == 0]"), ["b"])
        # ! binds tightest
        self.assertEqual(ids("$[?!@.x == 1]"), ["b", "c"])
        self.assertEqual(ids("$[?!( @.x == 1) || @.id == 'c']"), ["b", "c"])

    def test_existence_test_keeps_falsy_values(self):
        items = [{"v": False}, {"v": 0}, {"v": ""}, {"v": None}, {"v": []}, {}]
        matches = query_jsonpath(items, "$[?@.v]")
        self.assertEqual(len(matches), 5)
        self.assertNotIn({}, _values(matches))

    def test_bare_literals_and_value_functions_rejected_as_test_expr(self):
        for expr in ("$[?1]", "$[?true]", "$[?'x']", "$[?null]",
                     "$[?length(@.a)]", "$[?value(@.a)]"):
            with self.subTest(expr=expr):
                self.assertFalse(compile_jsonpath(expr)["valid_query"])

    def test_non_singular_queries_rejected_in_comparisons(self):
        for expr in ("$[?@.* == 1]", "$[?@[*] == 1]", "$[?@..a == 1]",
                     "$[?1 < @.*]"):
            with self.subTest(expr=expr):
                self.assertFalse(compile_jsonpath(expr)["valid_query"])

    def test_bool_never_equals_number(self):
        self.assertEqual(_values(self._query("$.items[?@.val == 1]")),
                         [self.doc["items"][1]])
        self.assertEqual(_values(self._query("$.items[?@.val == true]")),
                         [self.doc["items"][0]])
        self.assertEqual(_values(query_jsonpath([[True]], "$[?@[0] == 1]")), [])
        self.assertEqual(_values(query_jsonpath([[1]], "$[?@[0] == true]")), [])
        self.assertEqual(_values(query_jsonpath([{"a": 1, "b": 1.0}],
                                                "$[?@.a == @.b]")),
                         [{"a": 1, "b": 1.0}])

    def test_nothing_equality_and_ordering(self):
        # Nothing == Nothing is true; Nothing == value/null is false.
        matches = self._query("$.items[?@.val == @.absent]")
        self.assertEqual(_values(matches), [self.doc["items"][3]])
        matches = self._query("$.items[?@.val != @.absent]")
        self.assertEqual(len(matches), 3)
        matches = self._query("$.items[?@.val == null]")
        self.assertEqual(_values(matches), [self.doc["items"][2]])
        # <= expands to < or ==, so Nothing <= Nothing holds.
        matches = self._query("$.items[?@.val <= @.absent]")
        self.assertEqual(_values(matches), [self.doc["items"][3]])
        self.assertEqual(self._query("$.items[?@.val < @.absent]"), [])
        self.assertEqual(self._query("$.items[?@.val > @.absent]"), [])

    def test_less_than_only_numbers_or_strings(self):
        items = [{"a": 1, "b": 2}, {"a": "x", "b": "y"},
                 {"a": True, "b": 2}, {"a": [1], "b": [1]}, {"a": None, "b": 1}]
        # Compare against the original array indexes encoded in the path,
        # not the positional rank within the filtered result.
        def indexes(expr):
            return [int(m["path"][2:-1]) for m in query_jsonpath(items, expr)]
        self.assertEqual(indexes("$[?@.a < @.b]"), [0, 1])
        # <= expands to < or ==; True == 2 is false, arrays compare equal.
        self.assertEqual(indexes("$[?@.a <= @.b]"), [0, 1, 3])
        self.assertEqual(indexes("$[?@.b > @.a]"), [0, 1])
        self.assertEqual(indexes("$[?@.b >= @.a]"), [0, 1, 3])
        self.assertEqual(indexes("$[?@.a <= @.a]"), [0, 1, 2, 3, 4])

    def test_three_valued_not_and_or(self):
        items = [{"id": "both", "a": 1, "b": 1},
                 {"id": "only_a", "a": 1},
                 {"id": "neither"}]
        ids = lambda expr: [m["value"]["id"] for m in query_jsonpath(items, expr)]
        # Nothing && true -> Nothing (not selected); true && true selected
        self.assertEqual(ids("$[?@.a == 1 && @.b == 1]"), ["both"])
        # Nothing || true -> true
        self.assertEqual(ids("$[?@.b == 1 || @.a == 1]"), ["both", "only_a"])
        # !Nothing -> Nothing
        self.assertEqual(ids("$[?!(@.b == 1)]"), ["only_a", "neither"])
        # Nothing || Nothing -> Nothing
        self.assertEqual(ids("$[?@.b == 2 || @.c == 2]"), [])

    def test_filter_descendant_and_dollar_root(self):
        # descendant segment inside a filter-query is an existence test
        doc = {"items": [{"id": 1, "sub": {"v": 9}}, {"id": 2}]}
        self.assertEqual(
            [m["value"]["id"] for m in query_jsonpath(doc, "$.items[?@..v]")],
            [1])
        # '$' inside a filter always points at the original query document
        data = {"limit": 5, "rows": [{"n": 3}, {"n": 9}]}
        self.assertEqual(
            [m["value"]["n"] for m in query_jsonpath(data, "$.rows[?@.n < $.limit]")],
            [3])
        # filtering object members, then chaining another segment
        od = {"users": {"alice": {"age": 30}, "bob": {"age": 17}}}
        self.assertEqual(
            [m["path"] for m in query_jsonpath(od, "$.users[?@.age >= 18].age")],
            ["$['users']['alice']['age']"])

    def test_parentheses_and_double_negation(self):
        doc = [{"a": 1, "b": 0, "c": 1}]
        self.assertEqual(len(query_jsonpath(doc, "$[?(@.a == 1 || @.b == 1) && @.c == 1]")), 1)
        # !!existence collapses back to the existence result
        self.assertEqual(len(query_jsonpath(doc, "$[?!!@.a]")), 1)
        self.assertEqual(query_jsonpath(doc, "$[?!!@.missing]"), [])

    def test_deep_equality_strict_typing(self):
        # bool vs int stays distinct even inside arrays/objects
        self.assertEqual(
            query_jsonpath([{"x": [True]}], "$[?@.x == [true]]")[0]["value"],
            {"x": [True]})
        self.assertEqual(query_jsonpath([{"x": [True]}], "$[?@.x == [1]]"), [])
        # object literal compares deeply; int 1 and float 1.0 are equal
        self.assertEqual(
            [m["value"] for m in query_jsonpath(
                [{"x": {"k": 1.0}}], "$[?@.x == {'k': 1}]")],
            [{"x": {"k": 1.0}}])
        # nested arrays and empty container literals
        self.assertEqual(
            [m["value"] for m in query_jsonpath(
                [{"x": [1, [2, 3]]}], "$[?@.x == [1, [2, 3]]]")],
            [{"x": [1, [2, 3]]}])
        self.assertEqual(
            [m["value"] for m in query_jsonpath([{"x": []}], "$[?@.x == []]")],
            [{"x": []}])
        # int/float compare numerically at the top level too
        self.assertEqual(
            [m["value"] for m in query_jsonpath(
                [{"a": 1, "b": 1.0}], "$[?@.a == @.b]")],
            [{"a": 1, "b": 1.0}])

    # -- built-in functions --------------------------------------------------
    def test_length_semantics_and_signature(self):
        items = [{"s": "abc", "l": [1, 2], "o": {"k": 1}, "n": 3, "b": True, "z": None}]
        self.assertEqual(
            [m["value"] for m in query_jsonpath(items, "$[?length(@.s) == 3]")],
            [items[0]],
        )
        self.assertEqual(
            [m["value"] for m in query_jsonpath(items, "$[?length(@.l) == 2]")],
            [items[0]],
        )
        self.assertEqual(
            [m["value"] for m in query_jsonpath(items, "$[?length(@.o) == 1]")],
            [items[0]],
        )
        # Nothing length on numbers/bool/null -> Nothing == 1 is false
        self.assertEqual(query_jsonpath(items, "$[?length(@.n) == 1]"), [])
        self.assertEqual(query_jsonpath(items, "$[?length(@.b) == 1]"), [])
        self.assertEqual(query_jsonpath(items, "$[?length(@.z) == 1]"), [])
        # NodesType argument rejected, arity checked
        self.assertFalse(compile_jsonpath("$[?length(@.*) == 1]")["valid_query"])
        self.assertFalse(compile_jsonpath("$[?length(@.a, @.b) == 1]")["valid_query"])
        self.assertFalse(compile_jsonpath("$[?length() == 0]")["valid_query"])

    def test_count_semantics_and_signature(self):
        matches = self._query(
            "$.items[?length(@.label) == 3 || count(@.tags[*]) == 2]")
        self.assertEqual([m["value"]["id"] for m in matches], ["bool_t", "missing_v"])
        self.assertFalse(compile_jsonpath("$[?count(1) == 1]")["valid_query"])
        self.assertFalse(compile_jsonpath("$[?count(@.a, @.b) == 2]")["valid_query"])
        # count of an empty node list is 0
        self.assertEqual(
            [m["value"] for m in query_jsonpath([{"x": []}], "$[?count(@.x[*]) == 0]")],
            [{"x": []}],
        )

    def test_value_function(self):
        matches = self._query("$.items[?value(@.tags[*]) == 'core']")
        self.assertEqual([m["value"]["id"] for m in matches], ["int_1"])
        # zero or multiple selected nodes -> Nothing
        items = [{"id": "none", "tags": []},
                 {"id": "many", "tags": [1, 2]},
                 {"id": "one", "tags": [1]}]
        ids = lambda expr: [m["value"]["id"] for m in query_jsonpath(items, expr)]
        self.assertEqual(ids("$[?value(@.tags[*]) == 1]"), ["one"])
        self.assertFalse(compile_jsonpath("$[?value(1) == 1]")["valid_query"])

    def test_match_and_search_iregexp(self):
        items = [{"id": "ok", "s": "abxcd"},
                 {"id": "nl", "s": "ab\ncd"},
                 {"id": "num", "s": 5},
                 {"id": "short", "s": "ab"}]
        ids = lambda expr: [m["value"]["id"] for m in query_jsonpath(items, expr)]
        # full-string match; dot excludes LF/CR
        self.assertEqual(ids("$[?match(@.s, 'ab.cd')]"), ["ok"])
        self.assertEqual(ids("$[?search(@.s, 'b.cd')]"), ["ok"])
        # match anchors the whole string, search does not
        self.assertEqual(ids("$[?match(@.s, 'ab')]"), ["short"])
        self.assertEqual(ids("$[?search(@.s, 'ab')]"), ["ok", "nl", "short"])
        # non-string arguments and invalid I-Regexp yield LogicalFalse
        self.assertEqual(ids("$[?match(@.s, '(')]"), [])
        self.assertEqual(ids("$[?search(@.s, '(')]"), [])
        self.assertEqual(ids("$[?match(@.s, 5)]"), [])
        self.assertEqual(ids("$[?match(5, 'x')]"), [])
        # LogicalType function cannot be compared
        self.assertFalse(
            compile_jsonpath("$[?match(@.s, 'a') == true]")["valid_query"])
        self.assertFalse(
            compile_jsonpath("$[?search(@.s, 'a') == false]")["valid_query"])

    def test_iregexp_escape_and_class_rules(self):
        from jpathq.evaluator import _iregex_match
        # valid I-Regexp escapes of meta-characters
        self.assertTrue(_iregex_match("a\\.b", "a.b", True))
        self.assertFalse(_iregex_match("a\\.b", "axb", True))
        self.assertTrue(_iregex_match("a\\(b", "a(b", True))
        self.assertTrue(_iregex_match("a[0-9]b", "a5b", True))
        # escaped ] and \\ inside a character class are literal members;
        # the class still needs its own terminating ] afterwards.
        self.assertTrue(_iregex_match("a[\\]]b", "a]b", True))
        self.assertTrue(_iregex_match("a[\\\\]]b", "a\\]b", True))
        self.assertTrue(_iregex_match("[a\\-c]", "-", True))
        self.assertTrue(_iregex_match("[]a]", "]", True))
        self.assertTrue(_iregex_match("[^0-9]", "x", True))
        self.assertFalse(_iregex_match("[^0-9]", "7", True))
        # an escaped ] without a separate closing bracket leaves the class open
        self.assertFalse(_iregex_match("a[\\]b", "a]b", True))
        # Perl-style shorthands are not valid I-Regexp -> LogicalFalse
        self.assertFalse(_iregex_match("a\\db", "a1b", True))
        self.assertFalse(_iregex_match("a\\w+", "abc", False))
        # unbalanced class / dangling escape rejected
        self.assertFalse(_iregex_match("a[0-9", "a5", True))
        self.assertFalse(_iregex_match("a\\", "a", True))
        # search stays unanchored while match is whole-string
        self.assertTrue(_iregex_match("ab", "xxabxx", False))
        self.assertFalse(_iregex_match("ab", "xxabxx", True))

    def test_unknown_function_and_wrong_arity(self):
        for expr in ("$[?nope(@.a)]", "$[?count()]", "$[?match(@.a)]",
                     "$[?length(@.a, @.b)]"):
            with self.subTest(expr=expr):
                self.assertFalse(compile_jsonpath(expr)["valid_query"])

    # -- normalized path -----------------------------------------------------
    def test_normalized_path_formatting(self):
        self.assertEqual(format_normalized_path(()), "$")
        self.assertEqual(format_normalized_path((0, 1)), "$[0][1]")
        self.assertEqual(format_normalized_path(("a",)), "$['a']")
        name = "q'\\b\f\n\r\t\x01/"
        self.assertEqual(
            format_normalized_path((name,)),
            "$['q\\'\\\\b\\f\\n\\r\\t\\u0001/']",
        )
        # double quote and non-ASCII stay unescaped
        self.assertEqual(format_normalized_path(('quote"ok', "中")),
                         "$['quote\"ok']['中']")

    # -- string literal grammar ----------------------------------------------
    def test_string_literal_escapes(self):
        doc = {"a'b": 1, 'a"b': 4, "tab\there": 2, "uni": 3}
        self.assertEqual(query_jsonpath(doc, "$[\"a'b\"]")[0]["value"], 1)
        self.assertEqual(query_jsonpath(doc, "$['a\"b']")[0]["value"], 4)
        self.assertEqual(query_jsonpath(doc, "$[\"tab\\there\"]")[0]["value"], 2)
        self.assertEqual(query_jsonpath(doc, "$['\\u0075ni']")[0]["value"], 3)
        # the other quote's backslash escape is illegal
        self.assertFalse(compile_jsonpath("$['a\\\"b']")["valid_query"])
        self.assertFalse(compile_jsonpath('$["a\\\'b"]')["valid_query"])
        # unescaped control characters are illegal
        self.assertFalse(compile_jsonpath("$['a\nb']")["valid_query"])
        # lone surrogates are rejected; valid surrogate pairs combine
        self.assertFalse(compile_jsonpath("$['\\ud800']")["valid_query"])
        self.assertTrue(compile_jsonpath("$['\\ud83d\\ude00']")["valid_query"])
        self.assertEqual(
            query_jsonpath({"\U0001f600": 7}, "$['\\ud83d\\ude00']")[0]["value"], 7)

    # -- whitespace / overall shape ------------------------------------------
    def test_whitespace_rules(self):
        self.assertFalse(compile_jsonpath(" $.a")["valid_query"])
        self.assertFalse(compile_jsonpath("$.a ")["valid_query"])
        self.assertFalse(compile_jsonpath("$. a")["valid_query"])
        self.assertFalse(compile_jsonpath("$.. a")["valid_query"])
        self.assertTrue(compile_jsonpath("$[ 0 ]")["valid_query"])
        self.assertTrue(compile_jsonpath("$[?@.a == 1]")["valid_query"])
        self.assertFalse(compile_jsonpath("a.b")["valid_query"])
        self.assertFalse(compile_jsonpath("")["valid_query"])

    def test_malformed_queries_raise_jsonpatherror_not_indexerror(self):
        bad = [
            "$[", "$[?", "$.", "$..", "$[1 2]", "$[?@.a ==", "$[?(@.a]",
            "$[?@.a == ]", "$['unclosed", "$[1:] extra", "$[:::]", "$[,]",
            "$[?1 == ]", "$.a..", "$[?-]", "$[?@.a = 1]", "$[1,]",
        ]
        for expr in bad:
            with self.subTest(expr=expr):
                self.assertFalse(compile_jsonpath(expr)["valid_query"])
                with self.assertRaises(JSONPathError):
                    parse_jsonpath(expr)

    def test_root_only_query(self):
        doc = {"k": 1}
        matches = query_jsonpath(doc, "$")
        self.assertEqual(matches, [{"path": "$", "value": doc}])

    def test_query_operation_errors_invalidate_case(self):
        rep = evaluate_case({"operations": [{"op": "query", "query": "$[01]"}]})
        self.assertFalse(rep["valid"])
        rep = evaluate_case({"operations": [{"op": "query", "query": "$.a"}]})
        self.assertFalse(rep["valid"])
        rep = evaluate_case({"operations": [{"op": "frobnicate"}]})
        self.assertFalse(rep["valid"])

    def test_compile_operation_reports_invalid_query(self):
        rep = evaluate_case({"operations": [
            {"op": "compile", "query": "$[01]"},
            {"op": "compile", "query": "$.a"},
        ]})
        self.assertTrue(rep["valid"])
        self.assertFalse(rep["results"][0]["valid_query"])
        self.assertTrue(rep["results"][1]["valid_query"])


if __name__ == "__main__":
    unittest.main()

