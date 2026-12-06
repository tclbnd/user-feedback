import json
import subprocess
import sys
import unittest
from pathlib import Path

from selector import (
    SelectorError,
    evaluate,
    parse_query,
    selector_specificity,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def eval_queries(queries, dom=None):
    if dom is None:
        dom = {"tag": "html", "id": "doc", "children": []}
    return evaluate({"dom": dom, "selectors": list(queries)})["results"]


def ids_for(query, dom):
    row = eval_queries([query], dom)[0]
    assert "error" not in row, row
    return row["ids"]


class StrictFixtureGolden(unittest.TestCase):
    """The six queries shipped in fixtures/strict_csssel.json."""

    def setUp(self):
        fixture = json.loads((FIXTURES / "strict_csssel.json").read_text(encoding="utf-8"))
        self.rows = evaluate(fixture)["results"]

    def test_full_golden(self):
        self.assertEqual(
            self.rows,
            [
                {
                    "selector": "main > article.card",
                    "ids": ["lead", "side"],
                    "specificity": [0, 1, 2],
                },
                {
                    "selector": "article:has(> img) + :where(article, #tail)",
                    "ids": ["side"],
                    "specificity": [0, 0, 2],
                },
                {
                    "selector": "main > :nth-child(2 of .card, #missing)",
                    "ids": ["side"],
                    "specificity": [1, 1, 1],
                },
                {
                    "selector": "[lang|=en i][data-code^=ua i]",
                    "ids": ["lead"],
                    "specificity": [0, 2, 0],
                },
                {
                    "selector": "p:empty",
                    "ids": [],
                    "specificity": [0, 1, 1],
                },
                {
                    "selector": "article:not(main > #side, :unknown)",
                    "error": "UNSUPPORTED",
                },
            ],
        )

    def test_basic_fixture_still_golden(self):
        fixture = json.loads((FIXTURES / "basic_csssel.json").read_text(encoding="utf-8"))
        rows = evaluate(fixture)["results"]
        self.assertEqual(rows[0], {"selector": "article.note", "ids": ["harbor"],
                                   "specificity": [0, 1, 1]})
        self.assertEqual(rows[1]["ids"], ["summary"])
        self.assertEqual(rows[2]["ids"], ["intro"])
        self.assertEqual(rows[3]["ids"],
                         ["page", "harbor", "intro", "station", "summary"])


class Specificity(unittest.TestCase):
    def spec(self, q):
        return list(selector_specificity(parse_query(q)))

    def test_basic_buckets(self):
        self.assertEqual(self.spec("*"), [0, 0, 0])
        self.assertEqual(self.spec("p"), [0, 0, 1])
        self.assertEqual(self.spec(".a"), [0, 1, 0])
        self.assertEqual(self.spec("[a]"), [0, 1, 0])
        self.assertEqual(self.spec("#x"), [1, 0, 0])
        self.assertEqual(self.spec("p.a[b]:empty"), [0, 3, 1])
        self.assertEqual(self.spec("main > article.card"), [0, 1, 2])

    def test_logical_and_has_rules(self):
        self.assertEqual(self.spec(":where(#x, .a)"), [0, 0, 0])
        self.assertEqual(self.spec(":is(#x, .a)"), [1, 0, 0])
        self.assertEqual(self.spec("div:not(.a, #b)"), [1, 0, 1])
        self.assertEqual(self.spec("article:has(> img)"), [0, 0, 2])
        self.assertEqual(self.spec(":nth-child(2)"), [0, 1, 0])
        self.assertEqual(
            self.spec(":nth-child(2 of .card, #missing)"), [1, 1, 0]
        )
        self.assertEqual(
            self.spec("main > :nth-child(2 of .card, #missing)"), [1, 1, 1]
        )
        # Template layer can compare tuples directly: an id-bearing of-list
        # outweighs a plain class rule.
        self.assertGreater(tuple(self.spec(":nth-child(2 of #x)")),
                           tuple(self.spec(".card")))


class Diagnostics(unittest.TestCase):
    def error_code(self, q):
        row = eval_queries([q], {"tag": "div", "id": "r"})[0]
        self.assertIn("error", row, row)
        return row["error"]

    def test_syntax_errors(self):
        for q in ["", "   ", "article >", "> p", "[attr=", "[attr=]",
                  "article..card", "p, div", "a[b c]", "#", "."]:
            self.assertEqual(self.error_code(q), "SYNTAX", q)

    def test_unsupported(self):
        for q in ["::before", "p::after", ":hover", ":unknown",
                  ":unknown(x)", ":lang(en)", "div || span"]:
            self.assertEqual(self.error_code(q), "UNSUPPORTED", q)

    def test_bad_nth(self):
        for q in [":nth-child()", ":nth-child(abc)", ":nth-child(1.5)",
                  ":nth-child(2n+)", ":nth-child(n+)", ":nth-child(++2)",
                  ":nth-child(1 2)"]:
            self.assertEqual(self.error_code(q), "BAD_NTH", q)

    def test_nested_has(self):
        self.assertEqual(self.error_code(":has(:has(img))"), "NESTED_HAS")
        self.assertEqual(
            self.error_code(":has(.a:is(:has(img)))"), "NESTED_HAS"
        )
        # :has inside ordinary logical pseudos is allowed.
        row = eval_queries([":is(:has(img))"],
                           {"tag": "div", "id": "r", "children": [
                               {"tag": "img", "id": "i1"}]})[0]
        self.assertNotIn("error", row)
        self.assertEqual(row["ids"], ["r"])


class IdentifiersLevel3(unittest.TestCase):
    DOM = {
        "tag": "main",
        "id": "foo",
        "classes": ["123", "my-class"],
        "attributes": {"data-x": "v"},
        "children": [
            {"tag": "div", "id": "bar", "classes": ["escaped"]},
        ],
    }

    def test_escape_in_id_class_tag(self):
        # #\66 oo  -> #foo  (hex escape + consumed trailing space)
        self.assertEqual(ids_for(r"#\66 oo", self.DOM), ["foo"])
        # .\31 23 -> .123
        self.assertEqual(ids_for(r".\31 23", self.DOM), ["foo"])
        # \64 iv -> div
        self.assertEqual(ids_for(r"\64 iv", self.DOM), ["bar"])
        # ordinary hyphenated identifiers
        self.assertEqual(ids_for(".my-class", self.DOM), ["foo"])
        self.assertEqual(ids_for("[data-x=v]", self.DOM), ["foo"])

    def test_case_sensitivity_default(self):
        self.assertEqual(ids_for("MAIN", self.DOM), [])
        self.assertEqual(ids_for("[DATA-X=v]", self.DOM), [])
        self.assertEqual(ids_for("[data-x=V]", self.DOM), [])
        # the i flag relaxes value comparison only
        self.assertEqual(ids_for("[data-x=V i]", self.DOM), ["foo"])


class TreePositionAndCombinators(unittest.TestCase):
    DOM = {
        "tag": "section",
        "id": "box",
        "children": [
            "\n ",
            {"tag": "span", "id": "s1"},
            " ",
            {"comment": "layout noise"},
            {"tag": "span", "id": "s2"},
            {"tag": "span", "id": "s3", "classes": ["x"]},
            "\n",
        ],
    }

    def test_nth_child_counts_elements_only(self):
        self.assertEqual(ids_for("#box > :nth-child(1)", self.DOM), ["s1"])
        self.assertEqual(ids_for("#box > :nth-child(2)", self.DOM), ["s2"])
        self.assertEqual(ids_for("#box > :nth-child(3)", self.DOM), ["s3"])
        self.assertEqual(ids_for("#box > :first-child", self.DOM), ["s1"])
        self.assertEqual(ids_for("#box > :last-child", self.DOM), ["s3"])
        self.assertEqual(ids_for("#box > span:only-child", self.DOM), [])

    def test_nth_formulas(self):
        self.assertEqual(ids_for("#box > span:nth-child(odd)", self.DOM),
                         ["s1", "s3"])
        self.assertEqual(ids_for("#box > span:nth-child(even)", self.DOM),
                         ["s2"])
        self.assertEqual(ids_for("#box > span:nth-child(2n+1)", self.DOM),
                         ["s1", "s3"])
        self.assertEqual(ids_for("#box > span:nth-child(-n+2)", self.DOM),
                         ["s1", "s2"])
        self.assertEqual(ids_for("#box > span:nth-last-child(1)", self.DOM),
                         ["s3"])
        self.assertEqual(ids_for("#box > span:nth-last-child(2)", self.DOM),
                         ["s2"])
        self.assertEqual(ids_for("#box > span:nth-of-type(2)", self.DOM),
                         ["s2"])
        self.assertEqual(ids_for("#box > span:nth-last-of-type(2)", self.DOM),
                         ["s2"])

    def test_sibling_combinators_cross_noise(self):
        self.assertEqual(ids_for("#s1 + span", self.DOM), ["s2"])
        self.assertEqual(ids_for("#s1 ~ span", self.DOM), ["s2", "s3"])
        self.assertEqual(ids_for("#s3 ~ span", self.DOM), [])
        self.assertEqual(ids_for("#box > span", self.DOM), ["s1", "s2", "s3"])
        self.assertEqual(ids_for("#box span", self.DOM), ["s1", "s2", "s3"])

    def test_empty_counts_text_and_comments(self):
        dom = {"tag": "div", "id": "root", "children": [
            {"tag": "p", "id": "e_empty"},
            {"tag": "p", "id": "e_ws", "children": [" "]},
            {"tag": "p", "id": "e_comment", "children": [{"comment": "c"}]},
            {"tag": "p", "id": "e_text", "children": ["hi"]},
            {"tag": "p", "id": "e_el", "children": [{"tag": "span", "id": "z"}]},
        ]}
        self.assertEqual(ids_for("p:empty", dom), ["e_empty"])
        self.assertEqual(ids_for(":root", dom), ["root"])


class LogicalAndHasMatching(unittest.TestCase):
    DOM = {"tag": "main", "id": "m", "children": [
        {"tag": "article", "id": "a1", "classes": ["card"], "children": [
            "\n", {"tag": "img", "id": "i1"},
            {"tag": "p", "id": "p1", "children": ["x"]},
        ]},
        "\n",
        {"tag": "article", "id": "a2", "classes": ["card"], "children": [
            {"tag": "p", "id": "p2", "children": ["\t", {"comment": "c"}]},
        ]},
        {"tag": "aside", "id": "a3", "classes": ["card"], "children": [
            {"tag": "img", "id": "i2"},
        ]},
    ]}

    def test_has_variants(self):
        self.assertEqual(ids_for("article:has(> img)", self.DOM), ["a1"])
        # a3 contains an img but is an <aside>, so the article query excludes it.
        self.assertEqual(ids_for("article:has(img)", self.DOM), ["a1"])
        self.assertEqual(ids_for("main :has(> img)", self.DOM), ["a1", "a3"])
        self.assertEqual(ids_for("article:has(p:empty)", self.DOM), [])
        self.assertEqual(ids_for("article:has(p)", self.DOM), ["a1", "a2"])

    def test_adjacent_and_where(self):
        self.assertEqual(
            ids_for("article:has(> img) + :where(article, #a3)", self.DOM),
            ["a2"],
        )
        self.assertEqual(ids_for("#a1 + article", self.DOM), ["a2"])
        self.assertEqual(ids_for("#a2 ~ aside", self.DOM), ["a3"])

    def test_not_complex_list(self):
        self.assertEqual(
            ids_for("article:not(#a2, article:has(> img))", self.DOM),
            [],
        )
        self.assertEqual(
            ids_for("article:not(main > #a2)", self.DOM), ["a1"]
        )
        self.assertEqual(ids_for(":is(#a1, #missing, .card)", self.DOM),
                         ["a1", "a2", "a3"])

    def test_preorder_stable(self):
        row = eval_queries(["*"], self.DOM)[0]
        self.assertEqual(row["ids"],
                         ["m", "a1", "i1", "p1", "a2", "p2", "a3", "i2"])


class FixtureValidationAndCli(unittest.TestCase):
    def test_bad_fixture_raises(self):
        with self.assertRaises(ValueError):
            evaluate({})
        with self.assertRaises(ValueError):
            evaluate({"dom": {"tag": "div"}, "selectors": []})  # no id
        with self.assertRaises(ValueError):
            evaluate({"dom": {"tag": "div", "id": "r"}, "selectors": "p"})
        with self.assertRaises(ValueError):
            evaluate({"dom": "nope", "selectors": []})

    def test_cli_strict_fixture(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "csssel_check.py"),
             str(FIXTURES / "strict_csssel.json"), "--json"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["results"]), 6)
        self.assertEqual(data["results"][2]["ids"], ["side"])

    def test_cli_missing_fixture_is_bad_fixture(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "csssel_check.py"),
             str(ROOT / "does_not_exist.json")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "BAD_FIXTURE"})

    def test_cli_missing_argument_is_usage_error(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "csssel_check.py")],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
