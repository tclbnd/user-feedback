"""Unit tests for qparse: lexical rules, precedence, validation and evaluation."""
import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qparse import (  # noqa: E402
    QuerySchemaError,
    QuerySyntaxError,
    evaluate_case,
    evaluate_query,
    format_ast,
    parse_query,
    tokenize_query,
    tokenize_text,
)

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def error_code(query, schema=None):
    try:
        parse_query(query, schema)
    except QuerySyntaxError as exc:
        return exc.code
    raise AssertionError(f"expected QuerySyntaxError for query {query!r}")


def canonical(query, schema=None):
    # Formatting checks use the permissive policy so that purely negative
    # shapes (which the default 'reject' policy rejects) still render.
    merged = {"all_negative_policy": "match_all_minus", **(schema or {})}
    return parse_query(query, merged)["canonical"]


class BasicQParseTest(unittest.TestCase):
    """Original happy-path tests shipped with the repository."""

    def test_basic_boolean_search(self):
        case = load_fixture("basic_queries.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["canonical"], "(title:rag AND body:vector)")
        self.assertEqual(r0["matched_ids"], ["d1"])

    def test_basic_date_range_and_wildcard(self):
        case = load_fixture("basic_queries.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["matched_ids"], ["d1", "d2"])
        r2 = report["results"][2]
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["matched_ids"], ["d2"])


class TokenizerTest(unittest.TestCase):
    def test_tokenize_text_grammar(self):
        self.assertEqual(tokenize_text("Hybrid Vector Search"), ["hybrid", "vector", "search"])
        self.assertEqual(tokenize_text("gpt-4 and llm-ops"), ["gpt-4", "and", "llm-ops"])
        self.assertEqual(tokenize_text("2025-03-15"), ["2025-03-15"])
        self.assertEqual(tokenize_text("向量检索"), ["向", "量", "检", "索"])
        self.assertEqual(tokenize_text("!!!"), [])
        self.assertEqual(tokenize_text(None), [])

    def test_tokenize_query_classifies_operators(self):
        self.assertEqual(
            tokenize_query("a AND b OR c NOT d"),
            [("WORD", "a"), ("OP", "AND"), ("WORD", "b"), ("OP", "OR"),
             ("WORD", "c"), ("OP", "NOT"), ("WORD", "d")],
        )
        # Lowercase operator words are ordinary terms at the coarse level.
        self.assertEqual(tokenize_query("and or not"),
                         [("WORD", "and"), ("WORD", "or"), ("WORD", "not")])


class LexicalErrorTest(unittest.TestCase):
    def test_empty_query(self):
        self.assertEqual(error_code(""), "empty_query")
        self.assertEqual(error_code("   \t\n"), "empty_query")
        with self.assertRaises(QuerySyntaxError) as ctx:
            parse_query(None)
        self.assertEqual(ctx.exception.code, "empty_query")

    def test_unclosed_quote(self):
        self.assertEqual(error_code('"vector search'), "unclosed_quote")
        self.assertEqual(error_code('title:rag "broken'), "unclosed_quote")

    def test_empty_phrase(self):
        self.assertEqual(error_code('""'), "empty_phrase")
        self.assertEqual(error_code('"   "'), "empty_phrase")
        self.assertEqual(error_code('"!!!"'), "empty_phrase")
        # Punctuation around real words is fine.
        self.assertEqual(canonical('"hello, world!"'), '"hello world"')

    def test_empty_and_unbalanced_groups(self):
        self.assertEqual(error_code("title:rag AND ()"), "empty_group")
        self.assertEqual(error_code("( )"), "empty_group")
        self.assertEqual(error_code("(a"), "unbalanced_parens")
        self.assertEqual(error_code("a)"), "unbalanced_parens")
        self.assertEqual(error_code("((a)"), "unbalanced_parens")
        self.assertEqual(error_code("(a))"), "unbalanced_parens")

    def test_operator_position_errors(self):
        self.assertEqual(error_code("AND a"), "invalid_operator")
        self.assertEqual(error_code("OR a"), "invalid_operator")
        self.assertEqual(error_code("a OR"), "invalid_operator")
        self.assertEqual(error_code("a AND"), "invalid_operator")
        self.assertEqual(error_code("a AND OR b"), "invalid_operator")
        self.assertEqual(error_code("title:rag AND OR body:vector"), "invalid_operator")
        self.assertEqual(error_code("a AND b OR"), "invalid_operator")
        self.assertEqual(error_code("(a AND)"), "invalid_operator")

    def test_negation_attachment(self):
        self.assertEqual(canonical("-spam"), "(NOT spam)")
        self.assertEqual(canonical('-"low quality"'), '(NOT "low quality")')
        self.assertEqual(canonical("-tag:draft"), "(NOT tag:draft)")
        self.assertEqual(canonical("-(a OR b)"), "(NOT (a OR b))")
        self.assertEqual(canonical("NOT tag:draft"), "(NOT tag:draft)")

        self.assertEqual(error_code("-"), "invalid_negation")
        self.assertEqual(error_code("- term"), "invalid_negation")
        self.assertEqual(error_code("--term"), "invalid_negation")
        self.assertEqual(error_code("---x"), "invalid_negation")
        self.assertEqual(error_code("-)"), "invalid_negation")
        self.assertEqual(error_code("a NOT"), "invalid_negation")
        self.assertEqual(error_code("NOT )"), "invalid_negation")
        self.assertEqual(error_code("NOT OR a"), "invalid_negation")
        # Whitespace between '-' and the field is the strict fixture case.
        self.assertEqual(error_code("title:rag - body:vector"), "invalid_negation")

    def test_field_syntax_and_whitelist(self):
        self.assertEqual(error_code(":token"), "invalid_field_syntax")
        self.assertEqual(error_code("title:"), "invalid_field_syntax")
        self.assertEqual(error_code("title: rag"), "invalid_field_syntax")
        self.assertEqual(error_code("tag:(draft)"), "invalid_field_syntax")
        self.assertEqual(error_code("1abc:x"), "invalid_field_syntax")
        self.assertEqual(error_code("secret:token"), "unknown_field")
        self.assertEqual(canonical("TITLE:RAG"), "title:rag")
        self.assertEqual(canonical("TiTlE:RaG"), "title:rag")

    def test_field_whitelist_case_insensitive(self):
        schema = {"allowed_fields": ["Title", "Body"]}
        parsed = parse_query("TITLE:RAG", schema)
        self.assertEqual(parsed["canonical"], "title:rag")
        self.assertEqual(parsed["schema"]["allowed_fields"], ["title", "body"])
        self.assertEqual(error_code("date:2025-01-01", schema), "unknown_field")
        with self.assertRaises(QuerySchemaError):
            parse_query("a", {"allowed_fields": ["title", "TITLE"]})
        with self.assertRaises(QuerySchemaError):
            parse_query("a", {"allowed_fields": []})
        with self.assertRaises(QuerySchemaError):
            parse_query("a", {"allowed_fields": ["1bad"]})


class PrecedenceAndImplicitAndTest(unittest.TestCase):
    def test_operator_precedence(self):
        self.assertEqual(canonical("a OR b AND c"), "(a OR (b AND c))")
        self.assertEqual(canonical("a AND b OR c"), "((a AND b) OR c)")
        self.assertEqual(canonical("a AND b AND c"), "((a AND b) AND c)")
        self.assertEqual(canonical("a OR b OR c"), "((a OR b) OR c)")
        self.assertEqual(canonical("NOT a AND b"), "((NOT a) AND b)")
        self.assertEqual(canonical("NOT NOT a"), "(NOT (NOT a))")
        self.assertEqual(canonical("NOT a OR b"), "((NOT a) OR b)")

    def test_implicit_and(self):
        self.assertEqual(canonical("a b"), "(a AND b)")
        self.assertEqual(canonical("a b c"), "((a AND b) AND c)")
        self.assertEqual(canonical("a (b OR c)"), "(a AND (b OR c))")
        self.assertEqual(canonical("(a) b"), "(a AND b)")
        self.assertEqual(canonical("a OR b c"), "(a OR (b AND c))")
        self.assertEqual(canonical('"x y" -z'), '("x y" AND (NOT z))')
        self.assertEqual(canonical("a NOT b"), "(a AND (NOT b))")
        self.assertEqual(canonical("title:rag body:vector"), "(title:rag AND body:vector)")

    def test_group_depth_and_canonical_without_wrapper(self):
        p1 = parse_query("(a)")
        self.assertEqual(p1["canonical"], "a")
        self.assertEqual(p1["depth"], 1)
        p2 = parse_query("((a))")
        self.assertEqual(p2["canonical"], "a")
        self.assertEqual(p2["depth"], 2)
        p3 = parse_query("a OR (b AND c)")
        self.assertEqual(p3["depth"], 1)
        self.assertEqual(p3["canonical"], "(a OR (b AND c))")

    def test_lowercase_operators_are_terms(self):
        self.assertEqual(canonical("and or not"), "((and AND or) AND not)")


class DateRuleTest(unittest.TestCase):
    def test_valid_ranges_preserve_brackets(self):
        self.assertEqual(
            canonical("date:[2025-01-01 TO 2025-09-01]"),
            "date:[2025-01-01 TO 2025-09-01]")
        self.assertEqual(
            canonical("date:{2025-03-15 TO 2025-12-01]"),
            "date:{2025-03-15 TO 2025-12-01]")
        self.assertEqual(
            canonical("date:[2025-01-01 TO 2025-01-01]"),
            "date:[2025-01-01 TO 2025-01-01]")
        self.assertEqual(canonical("date:2025-03-15"), "date:2025-03-15")
        self.assertEqual(canonical("date:2024-02-29"), "date:2024-02-29")

    def test_unbounded_bounds(self):
        self.assertEqual(canonical("date:[* TO 2025-09-01]"),
                         "date:[* TO 2025-09-01]")
        self.assertEqual(canonical("date:[2025-01-01 TO *]"),
                         "date:[2025-01-01 TO *]")

    def test_date_error_codes(self):
        self.assertEqual(error_code("date:[2025-12-31 TO 2025-01-01]"),
                         "reversed_date_range")
        self.assertEqual(error_code("date:2025-02-29"), "invalid_date")
        self.assertEqual(error_code("date:[2025-02-29 TO 2025-03-01]"), "invalid_date")
        self.assertEqual(error_code("date:2025-13-01"), "invalid_date")
        self.assertEqual(error_code("date:2025-2-01"), "invalid_date")

        self.assertEqual(error_code("date:{2025-01-01 TO 2025-01-01]"),
                         "empty_date_range")
        self.assertEqual(error_code("date:[2025-01-01 TO 2025-01-01}"),
                         "empty_date_range")
        self.assertEqual(error_code("date:{2025-01-01 TO 2025-01-01}"),
                         "empty_date_range")

        self.assertEqual(error_code("date:[2025-01-01 2025-09-01]"), "invalid_range")
        self.assertEqual(error_code("date:[2025-01-01 to 2025-09-01]"), "invalid_range")
        self.assertEqual(error_code("date:[* TO *]"), "invalid_range")
        self.assertEqual(error_code("date:[2025-01-01 TO 2025-09-01"), "invalid_range")
        self.assertEqual(error_code("date:2025*"), "wildcard_not_allowed")
        self.assertEqual(error_code("date:*"), "wildcard_not_allowed")

    def test_range_requires_date_field(self):
        self.assertEqual(error_code("body:[2025-01-01 TO 2025-09-01]"),
                         "range_not_allowed")
        self.assertEqual(error_code("[2025-01-01 TO 2025-09-01]"),
                         "range_not_allowed")

    def test_custom_date_fields(self):
        schema = {"date_fields": ["body"]}
        parsed = parse_query("body:[2025-01-01 TO 2025-09-01]", schema)
        self.assertEqual(parsed["ast"]["kind"], "date_range")
        self.assertEqual(error_code("title:[2025-01-01 TO 2025-09-01]", schema),
                         "range_not_allowed")
        exact = parse_query("body:2025-03-15", schema)
        self.assertEqual(exact["ast"]["kind"], "date")
        # Opting date out of date_fields makes it an ordinary term field.
        schema_no_dates = {"date_fields": []}
        term = parse_query("date:2025-03-15", schema_no_dates)
        self.assertEqual(term["ast"]["kind"], "term")


class WildcardAndPhraseTest(unittest.TestCase):
    def test_valid_wildcards(self):
        self.assertEqual(canonical("llm*"), "llm*")
        self.assertEqual(canonical("gpt-4*"), "gpt-4*")
        self.assertEqual(canonical("tag:llm*"), "tag:llm*")
        node = parse_query("gpt-4*")["ast"]
        self.assertEqual(node, {"kind": "wildcard", "field": None, "value": "gpt-4"})

    def test_invalid_wildcards(self):
        self.assertEqual(error_code("*"), "invalid_wildcard")
        self.assertEqual(error_code("*vector"), "invalid_wildcard")
        self.assertEqual(error_code("f*o"), "invalid_wildcard")
        self.assertEqual(error_code("a**"), "invalid_wildcard")
        self.assertEqual(error_code("a*b*"), "invalid_wildcard")
        self.assertEqual(error_code("tag:*"), "invalid_wildcard")

    def test_star_inside_phrase_is_punctuation(self):
        parsed = parse_query('"a*b c?"')
        self.assertEqual(parsed["ast"]["kind"], "phrase")
        self.assertEqual(parsed["ast"]["tokens"], ["a", "b", "c"])
        self.assertEqual(parsed["canonical"], '"a b c"')

    def test_field_qualified_phrase(self):
        parsed = parse_query('title:"vector search"')
        self.assertEqual(parsed["ast"],
                         {"kind": "phrase", "field": "title", "tokens": ["vector", "search"]})
        self.assertEqual(parsed["canonical"], 'title:"vector search"')
        self.assertEqual(error_code('secret:"x"'), "unknown_field")


class SafetyLimitAndPolicyTest(unittest.TestCase):
    def test_depth_limit(self):
        self.assertEqual(error_code("(((title:rag)))", {"max_depth": 2}),
                         "max_depth_exceeded")
        ok = parse_query("((title:rag))", {"max_depth": 2})
        self.assertEqual(ok["depth"], 2)
        self.assertEqual(parse_query("(title:rag)", {"max_depth": 1})["depth"], 1)

    def test_term_limit(self):
        self.assertEqual(error_code("a b c d e", {"max_terms": 4}),
                         "max_terms_exceeded")
        ok = parse_query("a b c d", {"max_terms": 4})
        self.assertEqual(ok["term_count"], 4)
        too_many = " ".join(f"t{i}" for i in range(33))
        self.assertEqual(error_code(too_many), "max_terms_exceeded")
        exactly = " ".join(f"t{i}" for i in range(32))
        self.assertEqual(parse_query(exactly)["term_count"], 32)

    def test_all_negative_detection_and_policy(self):
        self.assertTrue(parse_query("-a", {"all_negative_policy": "match_all_minus"})["all_negative"])
        self.assertTrue(parse_query("NOT a", {"all_negative_policy": "match_all_minus"})["all_negative"])
        self.assertTrue(parse_query("-a -b", {"all_negative_policy": "match_all_minus"})["all_negative"])
        self.assertTrue(parse_query("a OR -b", {"all_negative_policy": "match_all_minus"})["all_negative"])
        self.assertFalse(parse_query("a")["all_negative"])
        self.assertFalse(parse_query("a AND -b")["all_negative"])
        self.assertEqual(error_code("-a"), "all_negative_query")
        self.assertEqual(error_code("-a -b"), "all_negative_query")
        self.assertEqual(error_code("NOT a"), "all_negative_query")
        self.assertEqual(error_code("a OR -b"), "all_negative_query")
        self.assertEqual(error_code("-a", {"all_negative_policy": "reject"}),
                         "all_negative_query")

    def test_invalid_schema_bounds(self):
        for bad in ({"max_depth": 0}, {"max_depth": -1}, {"max_depth": True},
                    {"max_depth": "8"}, {"max_terms": 0}, {"max_terms": 1.5},
                    {"max_terms": False}, {"all_negative_policy": "maybe"}):
            with self.assertRaises(QuerySchemaError):
                parse_query("a", bad)
        with self.assertRaises(QuerySchemaError):
            parse_query("a", {"default_fields": ["date"]})
        with self.assertRaises(QuerySchemaError):
            parse_query("a", {"date_fields": ["nope"]})
        with self.assertRaises(QuerySchemaError):
            parse_query("a", "not-a-dict")


class EvaluationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = load_fixture("strict_queries.json")
        cls.docs = cls.case["documents"]

    def test_exact_term_and_field_defaults(self):
        self.assertEqual(evaluate_query("body:vector", self.docs)["matched_ids"],
                         ["d1", "d3", "d4"])
        # d2 has "vectorized", which is not the exact token "vector".
        self.assertEqual(evaluate_query("body:vector", self.docs)["matched_ids"],
                         ["d1", "d3", "d4"])
        # Unqualified terms only hit default fields title/body.
        self.assertEqual(evaluate_query("alice", self.docs)["matched_ids"], [])
        self.assertEqual(evaluate_query("author:alice", self.docs)["matched_ids"], ["d1"])
        self.assertEqual(evaluate_query("prod", self.docs)["matched_ids"], [])
        self.assertEqual(evaluate_query("tag:prod", self.docs)["matched_ids"], ["d3"])

    def test_wildcard_prefix_matches_token_prefixes(self):
        self.assertEqual(evaluate_query("tag:llm*", self.docs)["matched_ids"],
                         ["d1", "d2"])
        self.assertEqual(evaluate_query("body:vector*", self.docs)["matched_ids"],
                         ["d1", "d2", "d3", "d4"])
        self.assertEqual(evaluate_query("body:vect*", self.docs)["matched_ids"],
                         ["d1", "d2", "d3", "d4"])

    def test_phrase_requires_contiguous_sequence(self):
        self.assertEqual(evaluate_query('"vector search"', self.docs)["matched_ids"], ["d1"])
        self.assertEqual(evaluate_query('"vector storage"', self.docs)["matched_ids"], ["d3"])
        self.assertEqual(evaluate_query('"search vector"', self.docs)["matched_ids"], [])
        # d4 contains "vector fast search": not contiguous.
        self.assertNotIn("d4", evaluate_query('"vector search"', self.docs)["matched_ids"])

    def test_phrase_does_not_cross_list_items_or_fields(self):
        schema = {"default_fields": ["tag"]}
        # d4 has separate tags "vector" and "search" -> no phrase match.
        self.assertEqual(
            evaluate_query('"vector search"', self.docs, schema)["matched_ids"], [])
        docs = [
            {"id": "a", "tag": ["vector search"]},
            {"id": "b", "tag": ["vector", "search"]},
            {"id": "c", "title": "vector", "body": "search"},
        ]
        self.assertEqual(evaluate_query('"vector search"', docs,
                                        {"default_fields": ["tag"]})["matched_ids"], ["a"])
        self.assertEqual(evaluate_query('"vector search"', docs)["matched_ids"], [])

    def test_cjk_phrase_sequence(self):
        docs = [{"id": "c1", "body": "向量检索引擎"},
                {"id": "c2", "body": "检索向量"}]
        self.assertEqual(evaluate_query('"向量检索"', docs)["matched_ids"], ["c1"])

    def test_date_boundary_semantics(self):
        self.assertEqual(
            evaluate_query("date:[2025-01-01 TO 2025-09-01]", self.docs)["matched_ids"],
            ["d1", "d2"])
        # Exclusive start: d1 exactly on the start bound is excluded.
        self.assertEqual(
            evaluate_query("date:{2025-03-15 TO 2025-12-01]", self.docs)["matched_ids"],
            ["d2", "d4"])
        # Exclusive end: d4 exactly on the end bound is excluded.
        self.assertEqual(
            evaluate_query("date:[2025-03-15 TO 2025-12-01}", self.docs)["matched_ids"],
            ["d1", "d2"])
        self.assertEqual(evaluate_query("date:2025-03-15", self.docs)["matched_ids"], ["d1"])
        # 2024-02-29 is a real leap-day and is present on d3.
        self.assertEqual(evaluate_query("date:2024-02-29", self.docs)["matched_ids"], ["d3"])

    def test_negation_and_match_all_minus(self):
        self.assertEqual(evaluate_query("-tag:prod", self.docs,
                                       {"all_negative_policy": "match_all_minus"})["matched_ids"],
                         ["d1", "d2", "d4"])
        result = evaluate_query("-tag:draft -tag:legacy", self.docs,
                                {"all_negative_policy": "match_all_minus"})
        self.assertEqual(result["matched_ids"], ["d1", "d3"])

    def test_precedence_evaluation(self):
        result = evaluate_query("title:rag OR body:vector AND NOT tag:draft", self.docs)
        self.assertEqual(result["matched_ids"], ["d1", "d3", "d4"])


class StrictFixtureAcceptanceTest(unittest.TestCase):
    """The reproduction command fixtures/strict_queries.json must fully conform."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("strict_queries.json"))

    def test_case_schema_is_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(len(self.report["results"]), 16)

    def test_operation_results(self):
        rows = self.report["results"]
        expectations = [
            # 0: precedence + implicit-free explicit chain
            ("search", True, None, "(title:rag OR (body:vector AND (NOT tag:draft)))",
             ["d1", "d3", "d4"]),
            # 1: field case + implicit AND with group + attached negation + phrase
            ("search", True, None,
             '(title:rag AND ("vector search" AND (NOT tag:legacy)))', ["d1"]),
            # 2: phrase restricted to tag defaults; list items never combine
            ("search", True, None, '"vector search"', []),
            # 3: mixed brackets, exclusive start boundary + negation
            ("search", True, None,
             "(date:{2025-03-15 TO 2025-12-01] AND (NOT tag:draft))", ["d4"]),
            # 4-9: lexical/validation error codes
            ("parse", False, "unclosed_quote", None, None),
            ("parse", False, "empty_group", None, None),
            ("parse", False, "unknown_field", None, None),
            ("parse", False, "reversed_date_range", None, None),
            ("parse", False, "invalid_date", None, None),
            ("parse", False, "invalid_wildcard", None, None),
            # 10: pure-negative query rejected by default policy
            ("search", False, "all_negative_query", None, []),
            # 11: same shape, opt-in match_all_minus
            ("search", True, None, "(NOT tag:prod)", ["d1", "d2", "d4"]),
            # 12-15: limits and syntax
            ("parse", False, "max_depth_exceeded", None, None),
            ("parse", False, "max_terms_exceeded", None, None),
            ("parse", False, "invalid_negation", None, None),
            ("parse", False, "invalid_operator", None, None),
        ]
        for index, (op, ok, code, canonical_expected, ids_expected) in enumerate(expectations):
            row = rows[index]
            self.assertEqual(row["op"], op, f"op {index}")
            self.assertEqual(row["ok"], ok, f"op {index}: {row}")
            self.assertEqual(row["error_code"], code, f"op {index}: {row}")
            if canonical_expected is not None:
                self.assertEqual(row["canonical"], canonical_expected, f"op {index}")
            if ids_expected is not None:
                self.assertEqual(row["matched_ids"], ids_expected, f"op {index}")
                self.assertEqual(row["match_count"], len(ids_expected), f"op {index}")

    def test_metrics_for_successful_rows(self):
        rows = self.report["results"]
        self.assertEqual(rows[0]["depth"], 0)
        self.assertEqual(rows[0]["term_count"], 3)
        self.assertFalse(rows[0]["all_negative"])
        self.assertEqual(rows[1]["depth"], 1)
        self.assertEqual(rows[1]["term_count"], 3)
        self.assertEqual(rows[3]["term_count"], 2)
        self.assertTrue(rows[11]["all_negative"])
        self.assertEqual(rows[11]["term_count"], 1)


class CaseContractTest(unittest.TestCase):
    def _case(self, **overrides):
        case = {
            "name": "t",
            "documents": [{"id": "d1", "title": "A", "date": "2025-01-01"}],
            "operations": [{"op": "parse", "query": "a"}],
        }
        case.update(overrides)
        return case

    def test_invalid_case_structures(self):
        invalid_cases = [
            None,
            {},
            {"operations": []},
            {"operations": [{"op": "parse"}]},
            {"operations": [{"op": "bogus", "query": "a"}]},
            {"operations": [{"op": "parse", "query": 42}]},
            {"operations": [{"op": "parse", "query": "a"}], "schema": []},
            {"operations": [{"op": "parse", "query": "a"}], "documents": {"id": "d1"}},
            self._case(documents=[{"id": "d1"}, {"id": "d1"}]),
            self._case(documents=[{"id": ""}]),
            self._case(documents=[{"id": "d1", "tags": [1, 2]}]),
            self._case(documents=[{"id": "d1", "date": "2025-02-29"}]),
            self._case(schema={"max_depth": 0}),
            self._case(schema={"allowed_fields": ["a", "A"]}),
        ]
        for case in invalid_cases:
            report = evaluate_case(case)
            self.assertFalse(report["valid"], f"expected invalid case: {case!r}")
            self.assertEqual(report["results"], [])
            self.assertTrue(report["error"])

    def test_query_error_keeps_case_valid(self):
        report = evaluate_case(self._case(operations=[
            {"op": "parse", "query": '"unclosed'},
            {"op": "search", "query": "secret:x"},
        ]))
        self.assertTrue(report["valid"])
        self.assertEqual([r["error_code"] for r in report["results"]],
                         ["unclosed_quote", "unknown_field"])
        search_row = report["results"][1]
        self.assertEqual(search_row["matched_ids"], [])
        self.assertEqual(search_row["match_count"], 0)

    def test_cli_main_contract(self):
        spec = importlib.util.spec_from_file_location("qparse_check", ROOT / "qparse_check.py")
        qparse_check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(qparse_check)

        # No arguments -> exit 2.
        self.assertEqual(qparse_check.main([]), 2)

        # The reproduction command must succeed and emit a JSON report array.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = qparse_check.main([str(FIXTURES / "strict_queries.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["results"]), 16)

        # Both fixtures together -> still exit 0.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = qparse_check.main([
                str(FIXTURES / "basic_queries.json"),
                str(FIXTURES / "strict_queries.json"),
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(json.loads(buf.getvalue())), 2)

        # Missing file -> read error report, exit 1.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = qparse_check.main([str(FIXTURES / "missing.json")])
        self.assertEqual(rc, 1)
        report = json.loads(buf.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertIn("read error", report["error"])


class FormatAstDirectTest(unittest.TestCase):
    def test_format_ast_shapes(self):
        self.assertEqual(format_ast({"kind": "term", "field": None, "value": "a"}), "a")
        self.assertEqual(format_ast({"kind": "wildcard", "field": "tag", "value": "llm"}),
                         "tag:llm*")
        self.assertEqual(format_ast({"kind": "phrase", "field": None, "tokens": ["x", "y"]}),
                         '"x y"')
        self.assertEqual(format_ast({"kind": "date", "field": "date", "value": "2025-01-01"}),
                         "date:2025-01-01")


if __name__ == "__main__":
    unittest.main()
