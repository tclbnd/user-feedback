"""Unit tests for sfvcodec (RFC 8941 / RFC 9651)."""
import json
import unittest
from pathlib import Path

from sfvcodec import SfvError, evaluate_case, parse_field, roundtrip_field, serialize_field

ROOT = Path(__file__).resolve().parent.parent


def item(bare, params=None):
    return {"kind": "item", "value": bare, "params": params or []}


class BasicSfvCodecTest(unittest.TestCase):
    def test_basic_headers_parse_and_canonical(self):
        case = json.loads((ROOT / "fixtures/basic_headers.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report)
        self.assertEqual(
            report["results"][0]["canonical"],
            'max-age=60, mode="strict", route=v1/api, stale=?0',
        )
        self.assertEqual(
            report["results"][1]["canonical"],
            'alpha, "edge-node", 42, :aGVsbG8=:',
        )

    def test_basic_item_serialize_and_roundtrip(self):
        case = json.loads((ROOT / "fixtures/basic_headers.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["results"][2]["canonical"], "cache-hit;ttl=30")
        self.assertTrue(report["results"][3]["idempotent"])
        self.assertEqual(report["results"][3]["canonical"], '3.25;unit="sec"')


class StrictFixtureTest(unittest.TestCase):
    def test_strict_batch_is_valid_and_idempotent(self):
        case = json.loads((ROOT / "fixtures/strict_sfv_batch.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report)
        for result in report["results"]:
            if result["op"] == "roundtrip":
                self.assertTrue(result["idempotent"], result)

    def test_strict_dict_canonical(self):
        case = json.loads((ROOT / "fixtures/strict_sfv_batch.json").read_text(encoding="utf-8"))
        results = evaluate_case(case)["results"]
        self.assertEqual(
            results[0]["canonical"],
            "hit;verified;zero=0, "
            'edge=(?1 "a, b; \\"c\\"" :cHJldGVuZA==: @1700000000);weight=0.0;active, '
            'label=%"caf%c3%a9 %e8%be%b9%e7%bc%98%22%25\\";tag=*/*',
        )

    def test_strict_list_canonical(self):
        case = json.loads((ROOT / "fixtures/strict_sfv_batch.json").read_text(encoding="utf-8"))
        results = evaluate_case(case)["results"]
        self.assertEqual(
            results[1]["canonical"],
            '();empty, (999999999999999 -999999999999999 @0 ::);ok, '
            '999999999999.999;rate=-0.05, %"%09%0a%7f%f0%9f%9a%80"',
        )

    def test_strict_serialize_canonical(self):
        case = json.loads((ROOT / "fixtures/strict_sfv_batch.json").read_text(encoding="utf-8"))
        results = evaluate_case(case)["results"]
        self.assertEqual(
            results[2]["canonical"],
            "r_even_zero=0.0, r_odd_up=0.002, r_even_down=0.002, neg_zero=0.0, "
            'flag;fast;off=?0, wrapped=(?1);note=%"'
            "%e8%be%b9%e7%bc%98%22%25\\%e8%a1%8c%0a\"",
        )


class WhitespaceAndDelimiterTest(unittest.TestCase):
    def assertRejected(self, field_type, raw):
        with self.assertRaises(SfvError):
            parse_field(field_type, raw=raw)

    def test_leading_tab_rejected(self):
        self.assertRejected("list", "\ta")
        self.assertRejected("dictionary", "\ta=1")
        self.assertRejected("item", "\t1")

    def test_trailing_tab_rejected(self):
        self.assertRejected("list", "a\t")
        self.assertRejected("dictionary", "a=1\t")

    def test_leading_and_trailing_sp_allowed(self):
        ast = parse_field("item", raw="   42   ")
        self.assertEqual(ast, item({"type": "integer", "value": 42}))

    def test_trailing_comma_rejected(self):
        self.assertRejected("list", "a, b,")
        self.assertRejected("dictionary", "a=1,")

    def test_empty_member_rejected(self):
        self.assertRejected("list", "a,,b")

    def test_tab_around_comma_allowed(self):
        ast = parse_field("list", raw="a\t,\tb")
        self.assertEqual([m["value"]["value"] for m in ast], ["a", "b"])

    def test_tab_inside_inner_list_rejected(self):
        self.assertRejected("list", "(a\tb)")

    def test_tab_after_parameter_semicolon_rejected(self):
        self.assertRejected("item", "a;\tb")

    def test_tab_around_equals_rejected(self):
        self.assertRejected("dictionary", "a\t=\t1")

    def test_multiline_lines_join_with_comma_space(self):
        ast = parse_field("list", lines=["a", "b", "c"])
        self.assertEqual(serialize_field("list", ast), "a, b, c")

    def test_lines_may_resume_split_parameterized_member(self):
        ast = parse_field("list", lines=["foo; bar=1", "baz"])
        self.assertEqual(serialize_field("list", ast), "foo;bar=1, baz")

    def test_commas_inside_quoted_string_and_display_string(self):
        ast = parse_field("list", raw='"a, b", %"x,y"')
        self.assertEqual(ast[0]["value"]["value"], "a, b")
        self.assertEqual(ast[1]["value"]["value"], "x,y")

    def test_comma_inside_inner_list_member(self):
        ast = parse_field("list", raw='("a, b; \\"c\\"" :cHJldGVuZA==:)')
        self.assertEqual(len(ast[0]["items"]), 2)
        self.assertEqual(ast[0]["items"][0]["value"]["value"], 'a, b; "c"')

    def test_trailing_garbage_rejected(self):
        self.assertRejected("item", "1 2")
        self.assertRejected("list", "a b")


class KeyAndBase64Test(unittest.TestCase):
    def assertRejected(self, field_type, raw):
        with self.assertRaises(SfvError):
            parse_field(field_type, raw=raw)

    def test_uppercase_key_rejected(self):
        self.assertRejected("dictionary", "Max=1")

    def test_uppercase_parameter_key_rejected(self):
        self.assertRejected("item", "a;TTL=1")

    def test_key_starting_with_digit_rejected(self):
        self.assertRejected("dictionary", "1a=1")

    def test_valid_key_characters(self):
        ast = parse_field("dictionary", raw="a-b_c.d*e=1")
        self.assertEqual(ast[0][0], "a-b_c.d*e")

    def test_serialize_rejects_bad_key(self):
        with self.assertRaises(SfvError):
            serialize_field("dictionary", [["Bad", item({"type": "integer", "value": 1})]])

    def test_non_canonical_base64_rejected(self):
        # "AB==" has non-zero unused trailing bits.
        self.assertRejected("list", ":AB==:")
        self.assertRejected("list", ":AB=:")

    def test_unpadded_base64_rejected(self):
        self.assertRejected("list", ":aGVsbG8:")

    def test_base64_invalid_alphabet_rejected(self):
        self.assertRejected("list", ":a-b_:")
        self.assertRejected("list", "::::")

    def test_empty_binary_ok(self):
        ast = parse_field("item", raw="::")
        self.assertEqual(ast, item({"type": "binary", "value": ""}))

    def test_serialize_rejects_non_canonical_base64(self):
        with self.assertRaises(SfvError):
            serialize_field("item", item({"type": "binary", "value": "AB=="}))

    def test_roundtrip_binary_preserved(self):
        self.assertEqual(parse_field("item", raw=":aGVsbG8=:"),
                         item({"type": "binary", "value": "aGVsbG8="}))


class NumberLimitTest(unittest.TestCase):
    def test_integer_bounds_accepted(self):
        self.assertEqual(parse_field("item", raw="999999999999999"),
                         item({"type": "integer", "value": 999999999999999}))
        self.assertEqual(parse_field("item", raw="-999999999999999"),
                         item({"type": "integer", "value": -999999999999999}))

    def test_integer_overflow_rejected(self):
        for raw in ("1000000000000000", "-1000000000000000", "9999999999999999"):
            with self.assertRaises(SfvError):
                parse_field("item", raw=raw)

    def test_decimal_bounds(self):
        self.assertEqual(parse_field("item", raw="999999999999.999")["value"],
                         {"type": "decimal", "value": "999999999999.999"})
        with self.assertRaises(SfvError):
            parse_field("item", raw="1000000000000.0")

    def test_decimal_requires_one_to_three_fractional_digits(self):
        for raw in ("1.", "1.0000", "1.2345"):
            with self.assertRaises(SfvError):
                parse_field("item", raw=raw)

    def test_negative_zero_normalized(self):
        self.assertEqual(parse_field("item", raw="-0")["value"], {"type": "integer", "value": 0})
        self.assertEqual(parse_field("item", raw="-0.000")["value"], {"type": "decimal", "value": "0.0"})
        self.assertEqual(parse_field("item", raw="@-0")["value"], {"type": "date", "value": 0})

    def test_plus_sign_rejected(self):
        with self.assertRaises(SfvError):
            parse_field("item", raw="+1")

    def test_decimal_half_even_rounding(self):
        cases = {
            "0.0005": "0.0",
            "0.0015": "0.002",
            "0.0025": "0.002",
            "0.0035": "0.004",
            "-0.0005": "0.0",
            "-0.0015": "-0.002",
            "-0.0004": "0.0",
            "1.2344": "1.234",
            "1.2345": "1.234",
            "1.2355": "1.236",
        }
        for raw, expected in cases.items():
            ast = serialize_field("item", item({"type": "decimal", "value": raw}))
            self.assertEqual(ast, expected, raw)

    def test_decimal_accepts_numeric_inputs(self):
        self.assertEqual(
            serialize_field("item", item({"type": "decimal", "value": 1})), "1.0")
        self.assertEqual(
            serialize_field("item", item({"type": "decimal", "value": -0.0})), "0.0")

    def test_decimal_integer_digit_limit_on_serialize(self):
        with self.assertRaises(SfvError):
            serialize_field("item", item({"type": "decimal", "value": "1000000000000.0"}))


class BooleanAndDateTest(unittest.TestCase):
    def test_boolean_true_parameter_omitted(self):
        ast = parse_field(
            "item",
            raw='a;flag=?1;off=?0;num=1',
        )
        self.assertEqual(serialize_field("item", ast), "a;flag;off=?0;num=1")

    def test_boolean_true_dictionary_member_omitted(self):
        ast = parse_field("dictionary", raw="a=?1, b=?1;p=?1, c=?0")
        self.assertEqual(serialize_field("dictionary", ast), "a, b;p, c=?0")

    def test_top_level_boolean_item_keeps_question_form(self):
        self.assertEqual(serialize_field("item", parse_field("item", raw="?1")), "?1")

    def test_inner_list_boolean_item_keeps_question_form(self):
        self.assertEqual(serialize_field("list", parse_field("list", raw="(?1 ?0)")), "(?1 ?0)")

    def test_invalid_boolean_rejected(self):
        for raw in ("?2", "?", "?true"):
            with self.assertRaises(SfvError):
                parse_field("item", raw=raw)

    def test_date_parsed_and_serialized(self):
        ast = parse_field("item", raw="@1700000000")
        self.assertEqual(ast, item({"type": "date", "value": 1700000000}))
        self.assertEqual(serialize_field("item", ast), "@1700000000")

    def test_negative_date(self):
        self.assertEqual(parse_field("item", raw="@-12345")["value"],
                         {"type": "date", "value": -12345})

    def test_date_requires_digits(self):
        for raw in ("@", "@x", "@1.5", "@+1"):
            with self.assertRaises(SfvError):
                parse_field("item", raw=raw)

    def test_date_serialize_range(self):
        with self.assertRaises(SfvError):
            serialize_field("item", item({"type": "date", "value": 10 ** 15}))


class DisplayStringTest(unittest.TestCase):
    def test_display_string_roundtrip(self):
        raw = '%"caf%c3%a9 %e8%be%b9%e7%bc%98%22%25\\"'
        ast = parse_field("item", raw=raw)
        self.assertEqual(ast, item({"type": "display_string", "value": 'café 边缘"%\\'}))
        self.assertEqual(serialize_field("item", ast), raw)

    def test_display_string_requires_lowercase_hex(self):
        for raw in ('%"%C3%A9"', '%"%c3%a_\"'):
            with self.assertRaises(SfvError):
                parse_field("item", raw=raw)

    def test_display_string_rejects_invalid_utf8(self):
        with self.assertRaises(SfvError):
            parse_field("item", raw='%"%c3"')

    def test_display_string_backslash_is_literal(self):
        ast = parse_field("item", raw='%"a\\\\b"')
        self.assertEqual(ast["value"]["value"], "a\\\\b")
        self.assertEqual(serialize_field("item", ast), '%"a\\\\b"')

    def test_display_string_control_characters_percent_encoded(self):
        ast = item({"type": "display_string", "value": "\t\n\x7f🚀"})
        self.assertEqual(serialize_field("item", ast), '%"%09%0a%7f%f0%9f%9a%80"')
        self.assertEqual(parse_field("item", raw='%"%09%0a%7f%f0%9f%9a%80"'), ast)

    def test_display_string_requires_percent_quote(self):
        for raw in ('%a', '%"', '%""extra'):
            with self.assertRaises(SfvError):
                parse_field("item", raw=raw)


class DuplicateAndStructureTest(unittest.TestCase):
    def test_dictionary_duplicate_keys_overwrite_first_position(self):
        ast = parse_field("dictionary", raw="a=1, b=2, a=3")
        self.assertEqual(ast, [["a", item({"type": "integer", "value": 3})],
                               ["b", item({"type": "integer", "value": 2})]])

    def test_parameter_duplicate_keys_overwrite_first_position(self):
        ast = parse_field("item", raw="a;p=1;q=2;p=3")
        self.assertEqual(ast["params"], [["p", {"type": "integer", "value": 3}],
                                         ["q", {"type": "integer", "value": 2}]])

    def test_serialize_deduplicates_pairs(self):
        ast = [["a", item({"type": "integer", "value": 1})],
               ["b", item({"type": "integer", "value": 2})],
               ["a", item({"type": "integer", "value": 3})]]
        self.assertEqual(serialize_field("dictionary", ast), "a=3, b=2")

    def test_empty_inner_list(self):
        self.assertEqual(serialize_field("list", parse_field("list", raw="()")), "()")

    def test_empty_list_and_dictionary(self):
        self.assertEqual(parse_field("list", raw="   "), [])
        self.assertEqual(parse_field("dictionary", raw=""), [])
        self.assertEqual(serialize_field("list", []), "")

    def test_empty_item_invalid(self):
        with self.assertRaises(SfvError):
            parse_field("item", raw="   ")

    def test_non_ascii_input_rejected(self):
        with self.assertRaises(SfvError):
            parse_field("item", raw='"café"')

    def test_string_requires_escaping(self):
        ast = parse_field("item", raw='"a\\\\b\\"c"')
        self.assertEqual(ast["value"]["value"], 'a\\b"c')
        self.assertEqual(serialize_field("item", ast), '"a\\\\b\\"c"')

    def test_invalid_string_escape_rejected(self):
        with self.assertRaises(SfvError):
            parse_field("item", raw='"a\\nb"')

    def test_roundtrip_helper_reports_idempotence(self):
        rt = roundtrip_field("dictionary", raw="a=1,  b=(1 2);p")
        self.assertTrue(rt["idempotent"])
        self.assertEqual(rt["canonical"], "a=1, b=(1 2);p")


class CaseEvaluationTest(unittest.TestCase):
    def test_malformed_case_reports_invalid_without_raising(self):
        bad_cases = [
            {"operations": [{"op": "parse", "field_type": "list"}]},
            {"operations": [{"op": "parse", "field_type": "list", "raw": "a", "lines": ["a"]}]},
            {"operations": [{"op": "serialize", "field_type": "item"}]},
            {"operations": [{"op": "serialize", "field_type": "item", "value": {"kind": "item"}}]},
            {"operations": [{"op": "parse", "field_type": "bogus", "raw": "a"}]},
            {"operations": "not-a-list"},
            "not-a-dict",
        ]
        for case in bad_cases:
            report = evaluate_case(case)
            self.assertFalse(report["valid"], case)
            self.assertTrue(report["error"])

    def test_strict_case_inline_errors_are_reported(self):
        report = evaluate_case({"operations": [{"op": "parse", "field_type": "list", "raw": "a,"}]})
        self.assertFalse(report["valid"])
        self.assertIn("trailing comma", report["error"])

    def test_serialize_rejects_float_integer_and_date(self):
        for bare in ({"type": "integer", "value": 1.5}, {"type": "date", "value": 1.5}):
            with self.assertRaises(SfvError):
                serialize_field("item", item(bare))


if __name__ == "__main__":
    unittest.main()
