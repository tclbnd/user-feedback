import json
from pathlib import Path
import unittest

from xpathdoc.engine import run

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads((FIXTURES / "basic_xpathdoc.json").read_text(encoding="utf-8"))

    def test_items_in_order(self):
        self.assertEqual(run(self.fixture)["results"][0],
                         {"type": "nodeset", "value": ["/0/0", "/0/1"]})

    def test_ordinal_and_text(self):
        self.assertEqual(run(self.fixture)["results"][1], {"type": "string", "value": "灯塔"})

    def test_attribute_paths(self):
        self.assertEqual(run(self.fixture)["results"][2]["value"], ["/0/0/@0", "/0/1/@0"])


class StrictFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = json.loads((FIXTURES / "strict_xpathdoc.json").read_text(encoding="utf-8"))
        cls.results = run(fixture)["results"]

    def test_attribute_predicate(self):
        self.assertEqual(self.results[0],
                         {"type": "nodeset", "value": ["/1/0/0", "/1/0/1", "/1/0/2"]})

    def test_reverse_axis_count(self):
        self.assertEqual(self.results[1], {"type": "number", "value": 2})

    def test_union_document_order(self):
        self.assertEqual(self.results[2]["value"],
                         ["/1/0/0", "/1/0/1", "/1/0/2", "/1/1", "/1/2/0", "/1/2/1"])

    def test_contains_merged_text(self):
        self.assertEqual(self.results[3], {"type": "boolean", "value": True})

    def test_string_value_skips_comment(self):
        self.assertEqual(self.results[4], {"type": "string", "value": "导读📘"})

    def test_substring_one_based(self):
        self.assertEqual(self.results[5], {"type": "string", "value": "目录"})

    def test_round(self):
        self.assertEqual(self.results[6], {"type": "number", "value": 1})

    def test_name_keeps_document_prefix(self):
        self.assertEqual(self.results[7], {"type": "string", "value": "d:tone"})

    def test_id_document_order(self):
        self.assertEqual(self.results[8],
                         {"type": "nodeset", "value": ["/1/0/0", "/1/0/2"]})

    def test_undefined_prefix(self):
        self.assertEqual(self.results[9], {"error": "UNDEFINED_PREFIX"})

    def test_wrong_arity(self):
        self.assertEqual(self.results[10], {"error": "WRONG_ARITY"})

    def test_absolute_path(self):
        self.assertEqual(self.results[11], {"type": "nodeset", "value": ["/1"]})


class ExpressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads((FIXTURES / "strict_xpathdoc.json").read_text(encoding="utf-8"))

    def evaluate(self, *queries):
        fixture = dict(self.fixture, queries=list(queries))
        return run(fixture)["results"]

    def test_axes(self):
        results = self.evaluate(
            "//item[@id='b']/preceding-sibling::item[1]",
            "//item[@id='b']/ancestor::group",
            "/catalog/q:note/following-sibling::*",
            "/catalog/group[2]/preceding::comment()",
            "//item[@id='a']//text()",
            "/descendant-or-self::node()/child::catalog",
            "//q:note/..",
            "//q:note/self::q:note",
        )
        self.assertEqual(results[0], {"type": "nodeset", "value": ["/1/0/0"]})
        self.assertEqual(results[1], {"type": "nodeset", "value": ["/1/0"]})
        self.assertEqual(results[2], {"type": "nodeset", "value": ["/1/2"]})
        self.assertEqual(results[3], {"type": "nodeset", "value": ["/1/1/1"]})
        self.assertEqual(results[4], {"type": "nodeset", "value": ["/1/0/0/0"]})
        self.assertEqual(results[5], {"type": "nodeset", "value": ["/1"]})
        self.assertEqual(results[6], {"type": "nodeset", "value": ["/1"]})
        self.assertEqual(results[7], {"type": "nodeset", "value": ["/1/1"]})

    def test_node_tests(self):
        results = self.evaluate(
            "/catalog/q:note/node()",
            "/catalog/q:note/text()",
            "//comment()",
            "/processing-instruction('stop')",
            "/node()",
            "//q:note/@*",
            "//q:note/namespace::*",
        )
        self.assertEqual(results[0]["value"], ["/1/1/0", "/1/1/1", "/1/1/2"])
        self.assertEqual(results[1]["value"], ["/1/1/0", "/1/1/2"])
        self.assertEqual(results[2]["value"], ["/1/1/1", "/1/3"])
        self.assertEqual(results[3]["value"], ["/2"])
        self.assertEqual(results[4]["value"], ["/0", "/1", "/2"])
        self.assertEqual(results[5]["value"], ["/1/1/@0", "/1/1/@1"])
        self.assertEqual(sorted(results[6]["value"]), ["/1/1/#k", "/1/1/#xml"])

    def test_predicates(self):
        results = self.evaluate(
            "//item[last()]",
            "(//item)[1]",
            "//item[position() mod 2 = 1]",
            "//group/item[2]",
            "//item[@id][2]",
            "//item[../@xml:lang]",
        )
        self.assertEqual(results[0]["value"], ["/1/0/2", "/1/2/1"])
        self.assertEqual(results[1]["value"], ["/1/0/0"])
        self.assertEqual(results[2]["value"],
                         ["/1/0/0", "/1/0/2", "/1/2/0"])
        self.assertEqual(results[3]["value"], ["/1/0/1", "/1/2/1"])
        self.assertEqual(results[4]["value"], ["/1/0/1"])
        self.assertEqual(results[5]["value"], [])

    def test_operators(self):
        results = self.evaluate(
            "1 + 2 * 3",
            "(1 + 2) * 3",
            "10 mod 3",
            "5 div 0",
            "-5 div 0",
            "0 div 0",
            "1 = 1 and 2 > 1 or false()",
            "//item = 'x'",
            "//item != 'x'",
            "//item > 6",
            "-//item[@id='a']",
            "true() = //item[@id]",
        )
        self.assertEqual(results[0], {"type": "number", "value": 7})
        self.assertEqual(results[1], {"type": "number", "value": 9})
        self.assertEqual(results[2], {"type": "number", "value": 1})
        self.assertEqual(results[3], {"type": "number", "value": "Infinity"})
        self.assertEqual(results[4], {"type": "number", "value": "-Infinity"})
        self.assertEqual(results[5], {"type": "number", "value": "NaN"})
        self.assertEqual(results[6], {"type": "boolean", "value": True})
        self.assertEqual(results[7], {"type": "boolean", "value": True})
        self.assertEqual(results[8], {"type": "boolean", "value": True})
        self.assertEqual(results[9], {"type": "boolean", "value": True})
        self.assertEqual(results[10], {"type": "number", "value": -2})
        self.assertEqual(results[11], {"type": "boolean", "value": True})

    def test_functions(self):
        results = self.evaluate(
            "concat('阅', '览', '室')",
            "starts-with('阅览室', '阅')",
            "substring-before('a-b-c', '-')",
            "substring-after('a-b-c', '-')",
            "substring('12345', 1.5, 2.6)",
            "substring('12345', 0, 3)",
            "string-length('导读📘')",
            "normalize-space('  档 案\t 入库  ')",
            "translate('bar', 'abc', 'ABC')",
            "not(//missing)",
            "sum(//item)",
            "floor(2.7)",
            "ceiling(2.1)",
            "round(-1.5)",
            "number('档案')",
            "local-name(//q:note)",
            "namespace-uri(//q:note)",
            "name(/processing-instruction()[1])",
            "count(//item | //item)",
            "string(//item[@id='b'])",
            "boolean(0)",
            "lang('en')",
        )
        self.assertEqual(results[0], {"type": "string", "value": "阅览室"})
        self.assertEqual(results[1], {"type": "boolean", "value": True})
        self.assertEqual(results[2], {"type": "string", "value": "a"})
        self.assertEqual(results[3], {"type": "string", "value": "b-c"})
        self.assertEqual(results[4], {"type": "string", "value": "234"})
        self.assertEqual(results[5], {"type": "string", "value": "12"})
        self.assertEqual(results[6], {"type": "number", "value": 3})
        self.assertEqual(results[7], {"type": "string", "value": "档 案 入库"})
        self.assertEqual(results[8], {"type": "string", "value": "BAr"})
        self.assertEqual(results[9], {"type": "boolean", "value": True})
        self.assertEqual(results[10], {"type": "number", "value": "NaN"})
        self.assertEqual(results[11], {"type": "number", "value": 2})
        self.assertEqual(results[12], {"type": "number", "value": 3})
        self.assertEqual(results[13], {"type": "number", "value": -1})
        self.assertEqual(results[14], {"type": "number", "value": "NaN"})
        self.assertEqual(results[15], {"type": "string", "value": "note"})
        self.assertEqual(results[16], {"type": "string", "value": "urn:catalog:reading"})
        self.assertEqual(results[17], {"type": "string", "value": "catalog"})
        self.assertEqual(results[18], {"type": "number", "value": 5})
        self.assertEqual(results[19], {"type": "string", "value": "x"})
        self.assertEqual(results[20], {"type": "boolean", "value": False})
        self.assertEqual(results[21], {"type": "boolean", "value": False})

    def test_signed_zero_and_infinity(self):
        results = self.evaluate(
            "round(-0.4)", "ceiling(-0.5)", "floor(-0.0)", "0 div 1", "1 div 0 mod 2",
        )
        self.assertEqual(results[0], {"type": "number", "value": -0.0})
        self.assertEqual(results[1], {"type": "number", "value": -0.0})
        self.assertEqual(results[2], {"type": "number", "value": -0.0})
        self.assertEqual(results[3], {"type": "number", "value": 0})
        self.assertEqual(results[4], {"type": "number", "value": "NaN"})

    def test_errors_do_not_stop_batch(self):
        results = self.evaluate(
            "$missing",
            "nosuchfunc(1)",
            "count('x')",
            "1 | //item",
            "(1 + 1)[2]",
            "1 / /",
            "count(//item)",
            "unknown:func()",
            "//item[",
            "",
        )
        self.assertEqual(results[0], {"error": "UNDEFINED_VARIABLE"})
        self.assertEqual(results[1], {"error": "UNKNOWN_FUNCTION"})
        self.assertEqual(results[2], {"error": "TYPE_ERROR"})
        self.assertEqual(results[3], {"error": "TYPE_ERROR"})
        self.assertEqual(results[4], {"error": "TYPE_ERROR"})
        self.assertEqual(results[5], {"error": "SYNTAX_ERROR"})
        self.assertEqual(results[6], {"type": "number", "value": 5})
        self.assertEqual(results[7], {"error": "UNDEFINED_PREFIX"})
        self.assertEqual(results[8], {"error": "SYNTAX_ERROR"})
        self.assertEqual(results[9], {"error": "SYNTAX_ERROR"})

    def test_namespaces(self):
        results = self.evaluate(
            "//q:*",
            "//k:note",
            "//q:note/@xml:lang",
            "string(//q:note/@xml:lang)",
            "//note/@d:tone",
        )
        self.assertEqual(results[0], {"type": "nodeset", "value": ["/1/1"]})
        self.assertEqual(results[1], {"error": "UNDEFINED_PREFIX"})
        self.assertEqual(results[2], {"type": "nodeset", "value": ["/1/1/@0"]})
        self.assertEqual(results[3], {"type": "string", "value": "zh-Hant"})
        self.assertEqual(results[4], {"error": "UNDEFINED_PREFIX"})


class FixtureValidationTests(unittest.TestCase):
    def test_invalid_fixtures(self):
        for bad in (None, [], {}, {"queries": "x"},
                    {"tree": {"type": "element"}, "queries": []},
                    {"tree": {"type": "root"}, "queries": [1]},
                    {"tree": {"type": "root"}, "queries": [], "namespaces": []}):
            with self.assertRaises(ValueError):
                run(bad)

    def test_batch_error_field(self):
        fixture = json.loads((FIXTURES / "basic_xpathdoc.json").read_text(encoding="utf-8"))
        report = run(fixture)
        self.assertIsNone(report["error"])
        self.assertEqual(len(report["results"]), len(fixture["queries"]))
