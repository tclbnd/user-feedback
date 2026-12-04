"""Unit tests for the strict tomlcfg TOML v1.0.0 engine.

Covers the regression surface of the strict service-manifest fixture:
duplicate-key/table ownership rules, sealed inline tables, array-of-tables
conflicts and targeting, multiline string decoding, strict number grammar,
the four date-time types with real calendar validation, plus the JSON case
evaluation contract.
"""
import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tomlcfg import (  # noqa: E402
    TomlError,
    evaluate_case,
    parse_datetime,
    parse_key_path,
    parse_toml,
    parse_value,
)


def parse(src):
    return parse_toml(src)


def assert_invalid(testcase, src):
    with testcase.assertRaises(TomlError):
        parse_toml(src)


def node(kind, value):
    return {"type": kind, "value": value}


def leaf(doc, *path):
    """Follow string keys / int indices and return a leaf node."""
    cur = doc
    for seg in path:
        cur = cur[seg]
    return cur


# ---------------------------------------------------------------------------
# Original smoke tests against the basic fixture
# ---------------------------------------------------------------------------
class BasicTomlCfgTest(unittest.TestCase):
    def test_basic_parse_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_toml.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["data"]["title"], {"type": "string", "value": "gateway"})
        self.assertEqual(r0["data"]["server"]["port"], {"type": "integer", "value": "8080"})
        self.assertEqual(r0["data"]["server"]["tls"], {"type": "bool", "value": "true"})

    def test_basic_get_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_toml.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"] and r1["found"])
        self.assertEqual(r1["value"], {"type": "string", "value": "widget"})


# ---------------------------------------------------------------------------
# The strict fixture itself: every operation has an intended outcome
# ---------------------------------------------------------------------------
class StrictFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = json.loads((ROOT / "fixtures/strict_toml.json").read_text(encoding="utf-8"))
        cls.report = evaluate_case(cls.case)

    def test_case_schema_is_valid(self):
        self.assertEqual(self.report["name"], "strict_toml")
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.report["results"]), len(self.case["operations"]))

    def test_operation_ok_flags(self):
        results = self.report["results"]
        # 0 happy path; 1-6 ownership/inline violations; 7 strings; 8 numbers;
        # 9 bad int; 10 datetimes; 11 bad calendar date; 12 get into AOT.
        expected_parse_ok = [True, False, False, False, False, False, False,
                             True, True, False, True, False]
        parse_results = [r for r in results if r["op"] == "parse"]
        self.assertEqual([r["ok"] for r in parse_results], expected_parse_ok)
        get_result = results[12]
        self.assertEqual(get_result["op"], "get")
        self.assertTrue(get_result["ok"])
        self.assertTrue(get_result["found"])

    def test_op0_service_manifest_tree(self):
        data = self.report["results"][0]["data"]
        self.assertEqual(
            data["site"],
            {"a.b": {"c": node("integer", "1")}},
        )
        self.assertEqual(
            data["a"],
            {"b": {"x": node("integer", "10")}, "y": node("integer", "20")},
        )
        self.assertEqual(
            data["products"],
            [
                {"name": node("string", "hammer"),
                 "meta": {"grade": node("string", "pro")}},
                {"name": node("string", "nail")},
            ],
        )

    def test_op7_multiline_strings_decoded(self):
        data = self.report["results"][7]["data"]
        self.assertEqual(
            data["m_basic"],
            node("string", "alpha beta\ngamma\""),
        )
        self.assertEqual(
            data["m_lit"],
            node("string", "keep \\\n  raw'"),
        )

    def test_op8_number_canonicalization(self):
        data = self.report["results"][8]["data"]
        self.assertEqual(data["d"], node("integer", "1000"))
        self.assertEqual(data["h"], node("integer", "255"))
        self.assertEqual(data["o"], node("integer", "493"))
        self.assertEqual(data["b"], node("integer", "165"))
        self.assertEqual(data["f1"], node("float", "1000000.0"))
        self.assertEqual(data["f2"], node("float", "-inf"))
        self.assertEqual(data["f3"], node("float", "nan"))

    def test_op10_four_datetime_types_canonical(self):
        data = self.report["results"][10]["data"]
        self.assertEqual(data["odt"],
                         node("datetime", "2024-02-29T08:30:00.5Z"))
        self.assertEqual(data["ldt"],
                         node("datetime-local", "2024-02-29T08:30:00"))
        self.assertEqual(data["ld"],
                         node("date-local", "2024-02-29"))
        self.assertEqual(data["lt"],
                         node("time-local", "08:30:00.12"))

    def test_op12_get_into_nested_array_of_tables(self):
        result = self.report["results"][12]
        self.assertEqual(result["value"], node("string", "core"))

    def test_cli_reports_zero_for_schema_valid_fixture(self):
        spec = importlib.util.spec_from_file_location("toml_check", ROOT / "toml_check.py")
        toml_check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(toml_check)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = toml_check.main([str(ROOT / "fixtures" / "strict_toml.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])


# ---------------------------------------------------------------------------
# Key paths
# ---------------------------------------------------------------------------
class KeyPathTest(unittest.TestCase):
    def test_bare_and_quoted_segments(self):
        self.assertEqual(parse_key_path("a"), ["a"])
        self.assertEqual(parse_key_path("a.b"), ["a", "b"])
        self.assertEqual(parse_key_path('site."a.b".\'c\''), ["site", "a.b", "c"])
        self.assertEqual(parse_key_path('"empty"'), ["empty"])
        self.assertEqual(parse_key_path('""'), [""])
        self.assertEqual(parse_key_path("''"), [""])
        self.assertEqual(parse_key_path("'a.b'"), ["a.b"])
        self.assertEqual(parse_key_path("a-b_c.0"), ["a-b_c", "0"])

    def test_escaped_quoted_key_decodes(self):
        self.assertEqual(parse_key_path('"a\\nb"'), ["a\nb"])
        self.assertEqual(parse_key_path('"\\u00e9"'), ["é"])

    def test_optional_whitespace_around_dots(self):
        self.assertEqual(parse_key_path("  a . b . c "), ["a", "b", "c"])
        self.assertEqual(parse_key_path("a\t.\t'b'"), ["a", "b"])

    def test_helpers_tolerate_outer_whitespace_and_reject_non_str(self):
        self.assertEqual(parse_key_path("\n  a.b \n"), ["a", "b"])
        self.assertEqual(parse_value("\n  42  \n"), node("integer", "42"))
        self.assertEqual(parse_datetime("  2024-02-29  "),
                         node("date-local", "2024-02-29"))
        with self.assertRaises(TomlError):
            parse_key_path(42)
        with self.assertRaises(TomlError):
            parse_value(None)
        with self.assertRaises(TomlError):
            parse_toml(123)

    def test_invalid_key_paths(self):
        for bad in ["", "a..b", ".a", "a.", "a@b", "a b",
                    '"""x"""', "'''y'''", 'a."', '"unterminated']:
            with self.assertRaises(TomlError, msg=f"expected failure for {bad!r}"):
                parse_key_path(bad)

    def test_document_accepts_spaces_inside_header_brackets(self):
        doc = parse("[ a . b ]\nx = 1\n")
        self.assertEqual(leaf(doc, "a", "b", "x"), node("integer", "1"))


# ---------------------------------------------------------------------------
# Duplicate keys and table ownership
# ---------------------------------------------------------------------------
class DuplicateAndOwnershipTest(unittest.TestCase):
    def test_duplicate_direct_key_rejected(self):
        assert_invalid(self, "a = 1\na = 2\n")
        assert_invalid(self, "[t]\na = 1\na = 2\n")

    def test_duplicate_dotted_key_rejected(self):
        assert_invalid(self, "a.b = 1\na.b = 2\n")
        assert_invalid(self, "a.b.c = 1\na.b.c = 2\n")
        assert_invalid(self, 'a."b" = 1\na.b = 2\n')

    def test_dotted_implicit_table_cannot_be_reopened_by_header(self):
        # The strict fixture operation #2.
        assert_invalid(self, "a.b = 1\n[a]\nc = 2\n")

    def test_dotted_implicit_table_allows_subheader(self):
        doc = parse("a.b = 1\n[a.c]\nd = 2\n")
        self.assertEqual(leaf(doc, "a", "b"), node("integer", "1"))
        self.assertEqual(leaf(doc, "a", "c", "d"), node("integer", "2"))

    def test_header_implicit_supertable_can_be_promoted(self):
        doc = parse("[a.b]\nx = 10\n[a]\ny = 20\n")
        self.assertEqual(leaf(doc, "a", "b", "x"), node("integer", "10"))
        self.assertEqual(leaf(doc, "a", "y"), node("integer", "20"))

    def test_duplicate_explicit_header_rejected(self):
        assert_invalid(self, "[a]\nx = 1\n[a]\ny = 2\n")
        assert_invalid(self, "[a.b]\nx = 1\n[a]\ny = 2\n[a.b]\nz = 3\n")

    def test_scalar_cannot_become_table(self):
        assert_invalid(self, "a = 1\n[a]\nx = 2\n")
        assert_invalid(self, "a = 1\n[a.b]\nx = 2\n")
        assert_invalid(self, "a = 1\n[[a]]\nx = 2\n")
        assert_invalid(self, "a.b = 1\n[a.b]\nx = 2\n")

    def test_static_array_cannot_become_table(self):
        assert_invalid(self, "a = [1, 2]\n[a]\nx = 1\n")
        assert_invalid(self, "a = [1, 2]\n[a.b]\nx = 1\n")
        assert_invalid(self, "a = []\n[[a]]\nx = 1\n")

    def test_explicit_subtable_cannot_be_extended_by_dotted_key(self):
        assert_invalid(self, "[a.b]\nx = 1\n[a]\nb.y = 2\n")

    def test_dotted_and_direct_collisions(self):
        assert_invalid(self, "a.b = 1\na = 2\n")
        assert_invalid(self, "a = 1\na.b = 2\n")

    def test_quoted_and_bare_paths_share_namespace(self):
        assert_invalid(self, 'a."b" = 1\n[a.b]\nx = 2\n')

    def test_deeply_nested_headers_and_dotted_keys(self):
        doc = parse("[x.y.z]\nw = 2\n[x.y]\nq = 3\n")
        self.assertEqual(leaf(doc, "x", "y", "z", "w"), node("integer", "2"))
        self.assertEqual(leaf(doc, "x", "y", "q"), node("integer", "3"))


# ---------------------------------------------------------------------------
# Inline tables
# ---------------------------------------------------------------------------
class InlineTableTest(unittest.TestCase):
    def test_empty_and_simple(self):
        self.assertEqual(parse("t = {}\n"), {"t": {}})
        doc = parse("t = { a = 1, b = \"x\", c = true }\n")
        self.assertEqual(doc["t"]["a"], node("integer", "1"))
        self.assertEqual(doc["t"]["b"], node("string", "x"))
        self.assertEqual(doc["t"]["c"], node("bool", "true"))

    def test_dotted_keys_inside_inline_table(self):
        doc = parse("t = { a.b = 1, a.c = 2 }\n")
        self.assertEqual(doc["t"], {"a": {"b": node("integer", "1"),
                                          "c": node("integer", "2")}})

    def test_multiline_inline_table_rejected(self):
        assert_invalid(self, "t = {\n  a = 1\n}\n")
        assert_invalid(self, "t = { a = 1\n}\n")
        assert_invalid(self, "t = {\na = 1 }\n")

    def test_newline_inside_nested_array_of_inline_rejected(self):
        assert_invalid(self, "t = { a = [1,\n 2] }\n")

    def test_trailing_comma_rejected(self):
        assert_invalid(self, "t = { a = 1, }\n")
        assert_invalid(self, "t = { a = 1, b = 2, }\n")

    def test_duplicate_keys_rejected(self):
        assert_invalid(self, "t = { a = 1, a = 2 }\n")
        assert_invalid(self, "t = { a.b = 1, a.b = 2 }\n")

    def test_nested_sealed_inline_cannot_be_extended_within_literal(self):
        assert_invalid(self, "t = { a = { b = 1 }, a.c = 2 }\n")
        assert_invalid(self, "t = { a.b = { c = 1 }, a.b.d = 2 }\n")
        assert_invalid(self, "t = { a = { b = 1 }, a = { c = 2 } }\n")
        assert_invalid(self, "t = { a = 1, a.b = 2 }\n")

    def test_closed_inline_table_sealed_against_dotted_extension(self):
        assert_invalid(self, "t = { a = 1 }\nt.b = 2\n")
        assert_invalid(self, "t = { a = 1 }\nt.sub.z = 3\n")

    def test_closed_inline_table_sealed_against_headers(self):
        assert_invalid(self, "t = { a = 1 }\n[t]\nx = 2\n")
        assert_invalid(self, "t = { a = 1 }\n[t.sub]\nx = 2\n")
        assert_invalid(self, "t = { a = { b = 1 } }\n[t.a]\nx = 2\n")
        assert_invalid(self, "t = { a = 1 }\n[[t.arr]]\nx = 1\n")


# ---------------------------------------------------------------------------
# Array of tables
# ---------------------------------------------------------------------------
class ArrayOfTablesTest(unittest.TestCase):
    def test_repeated_headers_append_and_subheaders_target_latest(self):
        doc = parse(
            "[[products]]\n"
            "name = \"hammer\"\n"
            "[products.meta]\n"
            "grade = \"pro\"\n"
            "[[products]]\n"
            "name = \"nail\"\n"
        )
        products = doc["products"]
        self.assertEqual(len(products), 2)
        self.assertEqual(products[0]["name"], node("string", "hammer"))
        self.assertEqual(products[0]["meta"]["grade"], node("string", "pro"))
        self.assertEqual(products[1]["name"], node("string", "nail"))
        self.assertNotIn("meta", products[1])

    def test_nested_array_of_tables(self):
        doc = parse("[[items]]\nid = 1\n[[items.tags]]\nlabel = \"core\"\n")
        tags = doc["items"][0]["tags"]
        self.assertEqual(tags[0]["label"], node("string", "core"))

    def test_deeply_nested_aot_resolves_through_latest_element(self):
        doc = parse("[[a.b]]\nc = 1\n[[a.b.d]]\ne = 2\n")
        self.assertEqual(doc["a"]["b"][0]["c"], node("integer", "1"))
        self.assertEqual(doc["a"]["b"][0]["d"][0]["e"], node("integer", "2"))

    def test_aot_conflicts_with_standard_table_both_orders(self):
        assert_invalid(self, "[products]\nname = \"x\"\n[[products]]\nname = \"y\"\n")
        assert_invalid(self, "[[products]]\nname = \"y\"\n[products]\nx = 1\n")

    def test_aot_conflicts_with_inline_static_array_and_scalar(self):
        assert_invalid(self, "t = { a = 1 }\n[[t]]\n")
        assert_invalid(self, "products = []\n[[products]]\nx = 1\n")
        assert_invalid(self, "products = [1]\n[[products]]\nx = 1\n")
        assert_invalid(self, "a = 1\n[[a]]\nx = 1\n")

    def test_standard_header_cannot_reopen_aot_path(self):
        assert_invalid(self, "[[items]]\nid = 1\n[items]\nname = \"x\"\n")


# ---------------------------------------------------------------------------
# Multiline and ordinary strings
# ---------------------------------------------------------------------------
class StringTest(unittest.TestCase):
    def test_multiline_basic_strips_opening_newline(self):
        doc = parse('s = """\nhello\nworld"""\n')
        self.assertEqual(doc["s"], node("string", "hello\nworld"))

    def test_multiline_basic_strips_crlf_opening_newline_and_normalizes(self):
        doc = parse('s = """\r\nabc\r\n"""\n')
        self.assertEqual(doc["s"], node("string", "abc\n"))

    def test_line_ending_backslash_trims_whitespace(self):
        doc = parse('s = """alpha \\\n   \t beta\ngamma"""\n')
        self.assertEqual(doc["s"], node("string", "alpha beta\ngamma"))
        doc = parse('s = """a\\\n\n\n  b"""\n')
        self.assertEqual(doc["s"], node("string", "ab"))
        doc = parse('s = """a\\   \n  b"""\n')
        self.assertEqual(doc["s"], node("string", "ab"))

    def test_multiline_literal_preserves_backslash_and_newlines(self):
        doc = parse("s = '''\nkeep \\\n  raw'''\n")
        self.assertEqual(doc["s"], node("string", "keep \\\n  raw"))

    def test_trailing_quote_allowance(self):
        self.assertEqual(parse('s = """abc""""\n')["s"], node("string", 'abc"'))
        self.assertEqual(parse('s = """abc"""""\n')["s"], node("string", 'abc""'))
        self.assertEqual(parse('s = """"""\n')["s"], node("string", ""))
        self.assertEqual(parse("s = '''abc''''\n")["s"], node("string", "abc'"))
        lit_two_tail = "s = '''abc" + "''" + "'''\n"
        self.assertEqual(parse(lit_two_tail)["s"], node("string", "abc''"))
        assert_invalid(self, 's = """abc""""""\n')
        assert_invalid(self, "s = '''abc''''''\n")

    def test_basic_escapes(self):
        doc = parse('s = "a\\b\\t\\n\\f\\r\\"\\\\\\u00e9\\U0001F600"\n')
        self.assertEqual(doc["s"]["value"], "a\b\t\n\f\r\"\\é😀")

    def test_invalid_escapes_and_unicode(self):
        for src in ['s = "\\a"\n', 's = "\\x20"\n', 's = "\\u12"\n',
                    's = "\\U1234567"\n', 's = "\\uD800"\n',
                    's = "\\U00110000"\n']:
            assert_invalid(self, src)

    def test_literal_strings_are_verbatim(self):
        # TOML source: s = 'a\n b"'<LF>  (the \n is backslash-n, literal)
        doc = parse("s = 'a\\n b\"'\n")
        self.assertEqual(doc["s"], node("string", "a\\n b\""))

    def test_controls_and_raw_newlines_rejected(self):
        assert_invalid(self, 's = "x\ny"\n')
        assert_invalid(self, "s = 'x\ny'\n")
        assert_invalid(self, 's = "x\x01y"\n')
        assert_invalid(self, "s = 'x\x7fy'\n")
        assert_invalid(self, "a = 1 # bad\x01\n")
        assert_invalid(self, "a = 1\rb = 2\n")

    def test_unclosed_strings_rejected(self):
        assert_invalid(self, 's = "oops\n')
        assert_invalid(self, "s = 'oops\n")
        assert_invalid(self, 's = """never ends\n')
        assert_invalid(self, "s = '''never ends\n")


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------
class NumberTest(unittest.TestCase):
    def test_decimal_integers_canonical(self):
        doc = parse("a = 42\nb = -7\nc = 0\nd = +0\ne = -0\nf = 1_000_000\n")
        self.assertEqual(doc["a"], node("integer", "42"))
        self.assertEqual(doc["b"], node("integer", "-7"))
        self.assertEqual(doc["c"], node("integer", "0"))
        self.assertEqual(doc["d"], node("integer", "0"))
        self.assertEqual(doc["e"], node("integer", "0"))
        self.assertEqual(doc["f"], node("integer", "1000000"))

    def test_prefixed_integers(self):
        doc = parse("h = 0x00_ff\no = 0o755\nb = 0b1010_0101\n")
        self.assertEqual(doc["h"], node("integer", "255"))
        self.assertEqual(doc["o"], node("integer", "493"))
        self.assertEqual(doc["b"], node("integer", "165"))

    def test_floats_canonical(self):
        doc = parse("a = 3.14\nb = 1e06\nc = 1.5e-3\nd = -0.0\ne = 1_000.5\n")
        self.assertEqual(doc["a"], node("float", "3.14"))
        self.assertEqual(doc["b"], node("float", "1000000.0"))
        self.assertEqual(doc["c"], node("float", "0.0015"))
        self.assertEqual(doc["d"], node("float", "-0.0"))
        self.assertEqual(doc["e"], node("float", "1000.5"))

    def test_special_floats(self):
        doc = parse("a = inf\nb = +inf\nc = -inf\nd = nan\ne = +nan\nf = -nan\n")
        self.assertEqual(doc["a"], node("float", "inf"))
        self.assertEqual(doc["b"], node("float", "inf"))
        self.assertEqual(doc["c"], node("float", "-inf"))
        self.assertEqual(doc["d"], node("float", "nan"))
        self.assertEqual(doc["e"], node("float", "nan"))
        self.assertEqual(doc["f"], node("float", "nan"))

    def test_invalid_numbers(self):
        bad = [
            "a = 01\n", "a = 00\n", "a = -00\n", "a = 0_0\n",
            "a = 1__0\n", "a = 1_\n", "a = _1\n",
            "a = 0x\n", "a = 0x_1\n", "a = 0X10\n", "a = +0x1\n",
            "a = 0o789\n", "a = 0o_755\n", "a = 0b2\n", "a = 0B101\n",
            "a = .5\n", "a = 1.\n", "a = 1.e2\n", "a = 1e\n",
            "a = 1.0e\n", "a = 01.2\n", "a = 1_e2\n", "a = 1.0_\n",
            "a = INF\n", "a = Nan\n", "a = Truex\n",
        ]
        for src in bad:
            with self.assertRaises(TomlError, msg=f"expected rejection for {src!r}"):
                parse_toml(src)

    def test_parse_value_helper_strict(self):
        self.assertEqual(parse_value("0x10"), node("integer", "16"))
        self.assertEqual(parse_value("1e06"), node("float", "1000000.0"))
        with self.assertRaises(TomlError):
            parse_value("01")


# ---------------------------------------------------------------------------
# Date-time types and calendar validation
# ---------------------------------------------------------------------------
class DateTimeTest(unittest.TestCase):
    def test_four_types_in_document(self):
        doc = parse(
            "odt = 2024-02-29 08:30:00.500z\n"
            "ldt = 2024-02-29t08:30:00.000\n"
            "ld = 2024-02-29\n"
            "lt = 08:30:00.120\n"
        )
        self.assertEqual(doc["odt"]["type"], "datetime")
        self.assertEqual(doc["odt"], node("datetime", "2024-02-29T08:30:00.5Z"))
        self.assertEqual(doc["ldt"]["type"], "datetime-local")
        self.assertEqual(doc["ldt"], node("datetime-local", "2024-02-29T08:30:00"))
        self.assertEqual(doc["ld"]["type"], "date-local")
        self.assertEqual(doc["ld"], node("date-local", "2024-02-29"))
        self.assertEqual(doc["lt"]["type"], "time-local")
        self.assertEqual(doc["lt"], node("time-local", "08:30:00.12"))

    def test_offset_variants_canonical(self):
        self.assertEqual(
            parse('a = 2024-02-29T08:30:00Z\n')["a"],
            node("datetime", "2024-02-29T08:30:00Z"),
        )
        self.assertEqual(
            parse('a = 2024-02-29t08:30:00z\n')["a"],
            node("datetime", "2024-02-29T08:30:00Z"),
        )
        self.assertEqual(
            parse('a = 2024-02-29T08:30:00+08:00\n')["a"],
            node("datetime", "2024-02-29T08:30:00+08:00"),
        )
        self.assertEqual(
            parse('a = 2024-02-29T08:30:00.100-05:30\n')["a"],
            node("datetime", "2024-02-29T08:30:00.1-05:30"),
        )

    def test_real_calendar_validation(self):
        # Leap day in a leap year is valid.
        self.assertEqual(parse('d = 2024-02-29\n')["d"],
                         node("date-local", "2024-02-29"))
        for src in [
            "d = 2023-02-29\n",   # not a leap year
            "d = 2024-04-31\n",   # April has 30 days
            "d = 2024-13-01\n",   # bad month
            "d = 2024-00-10\n",   # month zero
            "t = 24:00:00\n",     # hour out of range
            "t = 08:60:00\n",     # minute out of range
            "t = 08:30:60\n",     # second out of range
            "d = 2024-02-29T08:30:00+24:00\n",  # offset hour
            "d = 2024-02-29T08:30:00+08:60\n",  # offset minute
            "d = 2024-02-29T08:30:00.\n",       # fractional without digits
        ]:
            assert_invalid(self, src)

    def test_parse_datetime_helper(self):
        self.assertEqual(parse_datetime("2024-02-29"),
                         node("date-local", "2024-02-29"))
        self.assertIsNone(parse_datetime("42"))
        with self.assertRaises(TomlError):
            parse_datetime("2023-02-29")


# ---------------------------------------------------------------------------
# Arrays (value syntax)
# ---------------------------------------------------------------------------
class ArraySyntaxTest(unittest.TestCase):
    def test_multiline_comments_trailing_comma_heterogeneous(self):
        doc = parse("a = [\n  1,\n  2, # two\n  \"x\",\n  true,\n  [3, 4],\n  {k = 1},\n]\n")
        self.assertEqual(len(doc["a"]), 6)
        self.assertEqual(doc["a"][0], node("integer", "1"))
        self.assertEqual(doc["a"][2], node("string", "x"))
        self.assertEqual(doc["a"][5], {"k": node("integer", "1")})

    def test_empty_array(self):
        self.assertEqual(parse("a = []\n")["a"], [])

    def test_empty_elements_rejected(self):
        assert_invalid(self, "a = [1,,2]\n")
        assert_invalid(self, "a = [,1]\n")
        # Trailing commas are allowed; empty slots after a comma are not.
        self.assertEqual(parse("a = [1,]\n")["a"], [node("integer", "1")])
        assert_invalid(self, "a = [1, ,]\n")
        assert_invalid(self, "a = [1\n")


# ---------------------------------------------------------------------------
# Case evaluation / schema contract
# ---------------------------------------------------------------------------
class CaseEvaluationTest(unittest.TestCase):
    def run_case(self, case):
        return evaluate_case(case, default_name="fallback")

    def test_get_found_and_not_found(self):
        case = {"operations": [
            {"op": "get", "toml": "[[items]]\nid = 1\n", "path": ["items", 0, "id"]},
            {"op": "get", "toml": "a = 1\n", "path": ["a", "missing"]},
            {"op": "get", "toml": "a = 1\n", "path": ["a", "value"]},
            {"op": "get", "toml": "a = [1]\n", "path": ["a", 5]},
        ]}
        report = self.run_case(case)
        self.assertTrue(report["valid"])
        r0, r1, r2, r3 = report["results"]
        self.assertTrue(r0["found"])
        self.assertEqual(r0["value"], node("integer", "1"))
        self.assertTrue(r1["ok"] and not r1["found"])
        # A scalar leaf is not a table: descending into {"type","value"} fails.
        self.assertTrue(r2["ok"] and not r2["found"])
        self.assertTrue(r3["ok"] and not r3["found"])

    def test_get_invalid_toml_reports_ok_false(self):
        report = self.run_case({"operations": [
            {"op": "get", "toml": "a = 1\na = 2\n", "path": ["a"]}]})
        self.assertTrue(report["valid"])
        r = report["results"][0]
        self.assertFalse(r["ok"])
        self.assertFalse(r["found"])
        self.assertIsNone(r["value"])

    def test_invalid_schemas(self):
        bad_cases = [
            [],
            "not-an-object",
            {"operations": "nope"},
            {"operations": [{"op": "parse"}]},
            {"operations": [{"op": "parse", "toml": 123}]},
            {"operations": [{"op": "frobnicate", "toml": "a=1"}]},
            {"operations": [{"op": "get", "toml": "a=1"}]},
            {"operations": [{"op": "get", "toml": "a=1", "path": []}]},
            {"operations": [{"op": "get", "toml": "a=1", "path": ["a", -1]}]},
            {"operations": [{"op": "get", "toml": "a=1", "path": ["a", True]}]},
            {"operations": [{"op": "get", "toml": "a=1", "path": ["a", 1.5]}]},
            {"name": 123, "operations": []},
            {"operations": ["not-an-op-object"]},
        ]
        for case in bad_cases:
            report = self.run_case(case)
            self.assertFalse(report["valid"], msg=f"expected invalid schema for {case!r}")
            self.assertEqual(report["results"], [])
            self.assertTrue(report["error"])

    def test_non_string_name_falls_back_to_default(self):
        report = self.run_case({"name": 7, "operations": []})
        self.assertFalse(report["valid"])
        self.assertEqual(report["name"], "fallback")

    def test_cli_no_arguments_returns_2(self):
        spec = importlib.util.spec_from_file_location("toml_check", ROOT / "toml_check.py")
        toml_check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(toml_check)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = toml_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Usage", stderr.getvalue())

    def test_cli_basic_fixture_exits_zero(self):
        spec = importlib.util.spec_from_file_location("toml_check_basic", ROOT / "toml_check.py")
        toml_check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(toml_check)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = toml_check.main([str(ROOT / "fixtures" / "basic_toml.json")])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(buf.getvalue())[0]["valid"])


if __name__ == "__main__":
    unittest.main()

