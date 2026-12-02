"""Unit tests for uritempl (RFC 6570 Level 1-4)."""
import contextlib
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from uritempl import TemplateError, UriTemplate, evaluate_case, expand

ROOT = Path(__file__).resolve().parent.parent

# Variable set used by the examples in RFC 6570 section 3.2.
RFC_VARS = {
    "count": ["one", "two", "three"],
    "dom": ["example", "com"],
    "dub": "me/too",
    "hello": "Hello World!",
    "half": "50%",
    "var": "value",
    "who": "fred",
    "base": "http://example.com/home/",
    "path": "/foo/bar",
    "list": ["red", "green", "blue"],
    "keys": {"semi": ";", "dot": ".", "comma": ","},
    "v": "6",
    "x": "1024",
    "y": "768",
    "empty": "",
    "empty_keys": {},
    "undef": None,
}


class RfcExampleTest(unittest.TestCase):
    """Expansion examples lifted from RFC 6570 section 3.2."""

    CASES = [
        # 3.2.1 simple string expansion
        ("{var}", "value"),
        ("{hello}", "Hello%20World%21"),
        ("{half}", "50%25"),
        ("O{empty}X", "OX"),
        ("O{undef}X", "OX"),
        ("{x,y}", "1024,768"),
        ("{x,hello,y}", "1024,Hello%20World%21,768"),
        ("?{x,empty}", "?1024,"),
        ("?{x,undef}", "?1024"),
        ("?{undef,y}", "?768"),
        ("{var:3}", "val"),
        ("{var:30}", "value"),
        ("{list}", "red,green,blue"),
        ("{list*}", "red,green,blue"),
        ("{keys}", "semi,%3B,dot,.,comma,%2C"),
        ("{keys*}", "semi=%3B,dot=.,comma=%2C"),
        # 3.2.2 reserved expansion
        ("{+var}", "value"),
        ("{+hello}", "Hello%20World!"),
        ("{+half}", "50%25"),
        ("{base}index", "http%3A%2F%2Fexample.com%2Fhome%2Findex"),
        ("{+base}index", "http://example.com/home/index"),
        ("O{+empty}X", "OX"),
        ("O{+undef}X", "OX"),
        ("{+path}/here", "/foo/bar/here"),
        ("here?ref={+path}", "here?ref=/foo/bar"),
        ("up{+path}{var}/here", "up/foo/barvalue/here"),
        ("{+x,hello,y}", "1024,Hello%20World!,768"),
        ("{+path,x}/here", "/foo/bar,1024/here"),
        ("{+path:6}/here", "/foo/b/here"),
        ("{+list}", "red,green,blue"),
        ("{+list*}", "red,green,blue"),
        ("{+keys}", "semi,;,dot,.,comma,,"),
        ("{+keys*}", "semi=;,dot=.,comma=,"),
        # 3.2.3 fragment expansion
        ("{#var}", "#value"),
        ("{#hello}", "#Hello%20World!"),
        ("{#half}", "#50%25"),
        ("foo{#empty}", "foo#"),
        ("foo{#undef}", "foo"),
        ("{#x,hello,y}", "#1024,Hello%20World!,768"),
        ("{#path,x}/here", "#/foo/bar,1024/here"),
        ("{#path:6}/here", "#/foo/b/here"),
        ("{#list}", "#red,green,blue"),
        ("{#list*}", "#red,green,blue"),
        ("{#keys}", "#semi,;,dot,.,comma,,"),
        ("{#keys*}", "#semi=;,dot=.,comma=,"),
        # 3.2.4 label expansion with dot-prefix
        ("{.who}", ".fred"),
        ("{.who,who}", ".fred.fred"),
        ("{.half,who}", ".50%25.fred"),
        ("www{.dom*}", "www.example.com"),
        ("X{.var}", "X.value"),
        ("X{.empty}", "X."),
        ("X{.undef}", "X"),
        ("X{.var:3}", "X.val"),
        ("X{.list}", "X.red,green,blue"),
        ("X{.list*}", "X.red.green.blue"),
        ("X{.keys}", "X.semi,%3B,dot,.,comma,%2C"),
        ("X{.keys*}", "X.semi=%3B.dot=..comma=%2C"),
        ("X{.empty_keys}", "X"),
        ("X{.empty_keys*}", "X"),
        # 3.2.5 path segment expansion
        ("{/who}", "/fred"),
        ("{/who,who}", "/fred/fred"),
        ("{/half,who}", "/50%25/fred"),
        ("{/who,dub}", "/fred/me%2Ftoo"),
        ("{/var}", "/value"),
        ("{/var,empty}", "/value/"),
        ("{/var,undef}", "/value"),
        ("{/var,x}/here", "/value/1024/here"),
        ("{/var:1,var}", "/v/value"),
        ("{/list}", "/red,green,blue"),
        ("{/list*}", "/red/green/blue"),
        ("{/list*,path:4}", "/red/green/blue/%2Ffoo"),
        ("{/keys}", "/semi,%3B,dot,.,comma,%2C"),
        ("{/keys*}", "/semi=%3B/dot=./comma=%2C"),
        # 3.2.6 path-style parameter expansion
        ("{;who}", ";who=fred"),
        ("{;half}", ";half=50%25"),
        ("{;empty}", ";empty"),
        ("{;v,empty,who}", ";v=6;empty;who=fred"),
        ("{;v,bar,who}", ";v=6;who=fred"),
        ("{;x,y}", ";x=1024;y=768"),
        ("{;x,y,empty}", ";x=1024;y=768;empty"),
        ("{;x,y,undef}", ";x=1024;y=768"),
        ("{;hello:5}", ";hello=Hello"),
        ("{;list}", ";list=red,green,blue"),
        ("{;list*}", ";list=red;list=green;list=blue"),
        ("{;keys}", ";keys=semi,%3B,dot,.,comma,%2C"),
        ("{;keys*}", ";semi=%3B;dot=.;comma=%2C"),
        # 3.2.7 form-style query expansion
        ("{?who}", "?who=fred"),
        ("{?half}", "?half=50%25"),
        ("{?x,y}", "?x=1024&y=768"),
        ("{?x,y,empty}", "?x=1024&y=768&empty="),
        ("{?x,y,undef}", "?x=1024&y=768"),
        ("{?var:3}", "?var=val"),
        ("{?list}", "?list=red,green,blue"),
        ("{?list*}", "?list=red&list=green&list=blue"),
        ("{?keys}", "?keys=semi,%3B,dot,.,comma,%2C"),
        ("{?keys*}", "?semi=%3B&dot=.&comma=%2C"),
        # 3.2.8 form-style query continuation
        ("{&who}", "&who=fred"),
        ("{&half}", "&half=50%25"),
        ("{&x,y,empty}", "&x=1024&y=768&empty="),
        ("{&var:3}", "&var=val"),
        ("{&list}", "&list=red,green,blue"),
        ("{&list*}", "&list=red&list=green&list=blue"),
        ("{&keys}", "&keys=semi,%3B,dot,.,comma,%2C"),
        ("{&keys*}", "&semi=%3B&dot=.&comma=%2C"),
    ]

    def test_rfc_examples(self):
        for template, expected in self.CASES:
            with self.subTest(template=template):
                self.assertEqual(expand(template, RFC_VARS), expected)


class UndefinedAndEmptyTest(unittest.TestCase):
    def test_undefined_forms_are_omitted(self):
        for value in (None, [], [None, None], {}, {"a": None}):
            with self.subTest(value=value):
                self.assertEqual(expand("x{?v}y", {"v": value}), "xy")

    def test_empty_string_is_defined(self):
        self.assertEqual(expand("{?v}", {"v": ""}), "?v=")
        self.assertEqual(expand("{;v}", {"v": ""}), ";v")
        self.assertEqual(expand("{v}", {"v": ""}), "")
        self.assertEqual(expand("x{v}y", {"v": ""}), "xy")

    def test_empty_string_inside_list_and_map(self):
        self.assertEqual(expand("{?l*}", {"l": ["", "a"]}), "?l=&l=a")
        self.assertEqual(expand("{?m*}", {"m": {"a": "", "b": "x"}}), "?a=&b=x")

    def test_missing_variable_is_undefined(self):
        self.assertEqual(expand("a{?missing}b", {}), "ab")

    def test_null_items_inside_collections_are_skipped(self):
        self.assertEqual(expand("{?l}", {"l": ["a", None, "b"]}), "?l=a,b")
        self.assertEqual(expand("{?m}", {"m": {"a": "1", "b": None}}), "?m=a,1")


class EncodingTest(unittest.TestCase):
    def test_unreserved_never_encoded(self):
        value = "AZaz09-._~"
        self.assertEqual(expand("{v}", {"v": value}), value)

    def test_default_operator_encodes_reserved(self):
        self.assertEqual(expand("{v}", {"v": "a/b?c=d&e"}), "a%2Fb%3Fc%3Dd%26e")

    def test_reserved_operator_keeps_reserved(self):
        self.assertEqual(expand("{+v}", {"v": "a/b?c=d&e"}), "a/b?c=d&e")

    def test_stray_percent_is_encoded(self):
        self.assertEqual(expand("{v}", {"v": "50%"}), "50%25")
        self.assertEqual(expand("{+v}", {"v": "50%"}), "50%25")
        self.assertEqual(expand("{+v}", {"v": "100%zz"}), "100%25zz")

    def test_valid_pct_triplet_preserved_only_for_reserved(self):
        self.assertEqual(expand("{+v}", {"v": "a%20b%2Fc"}), "a%20b%2Fc")
        self.assertEqual(expand("{v}", {"v": "a%20b"}), "a%2520b")

    def test_space_and_unicode_encoded_as_uppercase_utf8(self):
        self.assertEqual(expand("{v}", {"v": "a b"}), "a%20b")
        self.assertEqual(expand("{v}", {"v": "é"}), "%C3%A9")
        self.assertEqual(expand("{v}", {"v": "路由🚀测试"}),
                         "%E8%B7%AF%E7%94%B1%F0%9F%9A%80%E6%B5%8B%E8%AF%95")

    def test_prefix_truncates_code_points_before_encoding(self):
        self.assertEqual(expand("{v:3}", {"v": "路由🚀测试"}),
                         "%E8%B7%AF%E7%94%B1%F0%9F%9A%80")
        self.assertEqual(expand("{v:1}", {"v": "é"}), "%C3%A9")
        self.assertEqual(expand("{v:2}", {"v": "é"}), "%C3%A9")

    def test_literal_text_encoding(self):
        self.assertEqual(expand("a b", {}), "a%20b")
        self.assertEqual(expand("a/b?c=d&e", {}), "a/b?c=d&e")
        self.assertEqual(expand("100%25", {}), "100%25")
        self.assertEqual(expand("100%zz", {}), "100%25zz")
        self.assertEqual(expand("a[0]#f", {}), "a[0]#f")
        self.assertEqual(expand("é", {}), "%C3%A9")


class ScalarConversionTest(unittest.TestCase):
    def test_scalars(self):
        self.assertEqual(expand("{v}", {"v": True}), "true")
        self.assertEqual(expand("{v}", {"v": False}), "false")
        self.assertEqual(expand("{v}", {"v": 42}), "42")
        self.assertEqual(expand("{v}", {"v": 1.5}), "1.5")
        self.assertEqual(expand("{v}", {"v": -3}), "-3")


class LevelTest(unittest.TestCase):
    def test_levels(self):
        cases = {
            "plain literal": 1,
            "https://x/{id}": 1,
            "{a}{b}": 1,
            "{+a}": 2,
            "{#a}": 2,
            "{a,b}": 3,
            "{.a}": 3,
            "{/a}": 3,
            "{;a}": 3,
            "{?a}": 3,
            "{&a}": 3,
            "{a:3}": 4,
            "{a*}": 4,
            "{+a:3}": 4,
            "{#a*}": 4,
            "x{a}{+b}{/c}{?d:2}": 4,
        }
        for template, expected in cases.items():
            with self.subTest(template=template):
                self.assertEqual(UriTemplate(template).level, expected)

    def test_variables_deduplicated_in_order(self):
        tmpl = UriTemplate("{a}{b}{a}{?c,b}")
        self.assertEqual(tmpl.variables, ["a", "b", "c"])

    def test_inspect_structure(self):
        info = UriTemplate("{+base}items{/segments*}{?tags,cjk:3}").inspect()
        self.assertEqual(info["level"], 4)
        self.assertEqual(info["variables"], ["base", "segments", "tags", "cjk"])
        self.assertEqual([e["operator"] for e in info["expressions"]], ["+", "/", "?"])
        self.assertEqual(
            info["expressions"][1]["varspecs"],
            [{"name": "segments", "prefix": None, "explode": True}],
        )
        self.assertEqual(
            info["expressions"][2]["varspecs"],
            [
                {"name": "tags", "prefix": None, "explode": False},
                {"name": "cjk", "prefix": 3, "explode": False},
            ],
        )


class SyntaxValidationTest(unittest.TestCase):
    INVALID = [
        None,
        123,
        "{",
        "}",
        "a}b",
        "{}",
        "{ }",
        "{=x}",
        "{,x}",
        "{!x}",
        "{@x}",
        "{|x}",
        "{+}",
        "{#}",
        "{.}",
        "{/}",
        "{;}",
        "{?}",
        "{&}",
        "{x,}",
        "{,x}",
        "{x,,y}",
        "{x{y}}",
        "{{x}}",
        "{fo o}",
        "{x:}",
        "{x:0}",
        "{x:01}",
        "{x:10000}",
        "{x:-1}",
        "{x:1:2}",
        "{x:2*}",
        "{*x}",
        "{x**}",
        "{a..b}",
        "{a.}",
        "{a!}",
        "{a?b}",
        "{a/b}",
        "{a#b}",
        "{a%zz}",
        "{a%2}",
    ]

    def test_invalid_templates_raise(self):
        for template in self.INVALID:
            with self.subTest(template=template):
                with self.assertRaises(TemplateError):
                    UriTemplate(template)

    def test_pct_encoded_varname_resolves(self):
        self.assertEqual(expand("{%41}", {"A": "x"}), "x")
        self.assertEqual(expand("{?%41}", {"A": "x"}), "?%41=x")

    def test_valid_edge_templates(self):
        for template in ("", "a", "{x}", "{+x}", "{%41}", "{a.b}", "{x:9999}"):
            with self.subTest(template=template):
                UriTemplate(template)  # must not raise

    def test_expand_rejects_nested_values(self):
        for value in ([[1]], [{"a": 1}], {"a": [1]}, {"a": {"b": 1}}, object()):
            with self.subTest(value=value):
                with self.assertRaises(TemplateError):
                    expand("{v}", {"v": value})

    def test_expand_rejects_non_finite_numbers(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                with self.assertRaises(TemplateError):
                    expand("{v}", {"v": value})

    def test_prefix_not_allowed_on_collections(self):
        with self.assertRaises(TemplateError):
            expand("{v:2}", {"v": ["ab", "cd"]})
        with self.assertRaises(TemplateError):
            expand("{v:2}", {"v": {"a": "b"}})

    def test_variables_must_be_mapping(self):
        with self.assertRaises(TemplateError):
            expand("{v}", ["not", "a", "dict"])


class CaseEvaluationTest(unittest.TestCase):
    def test_fixture_suite_expansion(self):
        case = json.loads((ROOT / "fixtures/rfc6570_suite.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])

        first = report["results"][0]
        self.assertEqual(first["op"], "expand")
        self.assertEqual(first["level"], 4)
        self.assertEqual(
            first["uri"],
            "https://api.example.com/v2/resources/teams/core/docs/2026/12/report"
            ";empty;status=open;tag=a%2Fb;flag"
            "?tags=red&tags=green&tags=blue&empty="
            "&hello=Hello&cjk=%E8%B7%AF%E7%94%B1%F0%9F%9A%80"
            "#50%25,a%20b%2Fc",
        )

        second = report["results"][1]
        self.assertEqual(
            second["uri"],
            "https://cdn.api.example.com/search/%E8%B7%AF%E7%94%B1"
            "?filters=status,open,tag,a%2Fb,flag,",
        )
        self.assertEqual(second["variables"], ["dom", "cjk", "filters"])

        third = report["results"][2]
        self.assertEqual(third["op"], "inspect")
        self.assertEqual(third["level"], 4)
        self.assertEqual(third["variables"], ["base", "segments", "tags", "cjk"])

        batch = report["results"][3]
        self.assertEqual(
            batch["uris"],
            [
                "https://api.example.com/v2/2026/12/report?q=a%2Bb&page=1",
                "https://api.example.com/v2/archive/q4?q=",
            ],
        )

    def test_operation_variables_override_and_null_undefines(self):
        case = {
            "variables": {"a": "base", "b": "keep"},
            "operations": [
                {
                    "op": "expand",
                    "template": "https://x/{a}/{b}",
                    "variables": {"a": None},
                }
            ],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(report["results"][0]["uri"], "https://x//keep")

    def test_batch_items_merge_over_case_variables(self):
        case = {
            "variables": {"base": "https://x", "q": "default"},
            "operations": [
                {
                    "op": "expand_batch",
                    "template": "{+base}{?q,page}",
                    "items": [{"page": 2}, {"q": "override"}],
                }
            ],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(
            report["results"][0]["uris"],
            ["https://x?q=default&page=2", "https://x?q=override"],
        )

    def test_invalid_case_reports_error(self):
        report = evaluate_case({"operations": [{"op": "expand", "template": "{=x}"}]})
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertIn("operator", report["error"])

    def test_invalid_op_reports_error(self):
        report = evaluate_case({"operations": [{"op": "nope"}]})
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])

    def test_non_dict_case_reports_error(self):
        report = evaluate_case(["not", "a", "case"])
        self.assertFalse(report["valid"])
        self.assertIn("case must be a JSON object", report["error"])

    def test_default_name(self):
        report = evaluate_case({"operations": []}, default_name="stem")
        self.assertEqual(report["name"], "stem")


class BasicRouteFixtureTest(unittest.TestCase):
    def test_basic_route_expand_and_inspect(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(
            report["results"][0]["uri"],
            "https://api.example.com/v1/tenants/acme_corp/orders/ord-2026-01",
        )
        self.assertEqual(report["results"][0]["level"], 1)
        self.assertEqual(report["results"][1]["variables"], ["tenant", "order_id"])

    def test_basic_route_batch(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(
            report["results"][2]["uris"],
            [
                "https://api.example.com/v1/releases/v1.0~beta/items/alpha",
                "https://api.example.com/v1/releases/v1.0~beta/items/beta_2",
            ],
        )


class CliTest(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "uri_expand.py"), *map(str, args)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )

    @contextlib.contextmanager
    def _temp_case(self, payload):
        """Write *payload* to a temp JSON file without requiring cleanup rights."""
        fd, name = tempfile.mkstemp(suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            yield Path(name)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass

    def test_no_arguments_exits_2(self):
        result = self._run()
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage", result.stderr)

    def test_valid_fixtures_exit_0(self):
        result = self._run(ROOT / "fixtures/basic_routes.json",
                           ROOT / "fixtures/rfc6570_suite.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        reports = json.loads(result.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_routes", "rfc6570_suite"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_invalid_case_exits_1(self):
        payload = {"name": "bad",
                   "operations": [{"op": "expand", "template": "{=x}"}]}
        with self._temp_case(payload) as path:
            result = self._run(path)
        self.assertEqual(result.returncode, 1)
        reports = json.loads(result.stdout)
        self.assertFalse(reports[0]["valid"])
        self.assertEqual(reports[0]["results"], [])

    def test_missing_file_exits_1(self):
        result = self._run(ROOT / "fixtures" / "does-not-exist.json")
        self.assertEqual(result.returncode, 1)
        self.assertIn("read error", json.loads(result.stdout)[0]["error"])


if __name__ == "__main__":
    unittest.main()
