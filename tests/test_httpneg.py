"""Unit tests for the RFC 9110 httpneg negotiation / range engine.

Covers the original basic fixture plus every defect called out by the
strict_rfc9110 fixture and the RFC 9110 §12 / §13.1.5 / §14 rules
summarized in README.md.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Allow ``python3 tests/test_httpneg.py`` as well as ``python3 -m unittest``.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from httpneg import (  # noqa: E402
    NegotiationError,
    evaluate_case,
    evaluate_if_range,
    evaluate_range,
    negotiate_representation,
    parse_accept,
    parse_accept_language,
    parse_etag,
    parse_http_date,
    parse_qvalue,
    parse_range_header,
)

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class BasicHttpNegTest(unittest.TestCase):
    def test_basic_negotiation_and_range(self):
        case = load_fixture("basic_negotiation.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        r = report["results"]
        self.assertEqual(r[0]["status"], 200)
        self.assertEqual(r[0]["selected"], "json_gzip_en")
        self.assertEqual(r[0]["quality"],
                         {"accept": 0.9, "encoding": 1.0,
                          "language": 1.0, "combined": 0.9})
        self.assertEqual(r[0]["vary"],
                         ["Accept", "Accept-Encoding", "Accept-Language"])
        self.assertEqual(r[1]["status"], 206)
        self.assertEqual(r[1]["if_range_matched"], True)
        self.assertEqual(r[1]["content_range"], "bytes 0-99/1000")
        self.assertEqual(r[1]["ranges"][0]["length"], 100)

    def test_basic_dispatch(self):
        case = load_fixture("basic_negotiation.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        r2 = report["results"][2]
        self.assertEqual(r2["status"], 206)
        self.assertEqual(r2["selected"], "text_en")
        self.assertEqual(r2["if_range_matched"], None)
        self.assertEqual(r2["ranges"][0]["length"], 10)
        self.assertEqual(r2["content_range"], "bytes 10-19/200")
        # Single variant -> only the header that is actually present is Vary.
        self.assertEqual(r2["vary"], ["Accept"])

    def test_cli_exits_zero_on_both_fixtures(self):
        proc = subprocess.run(
            [sys.executable, "-B", "neg_check.py",
             "fixtures/basic_negotiation.json",
             "fixtures/strict_rfc9110.json"],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_negotiation", "strict_rfc9110"])
        self.assertTrue(all(r["valid"] for r in reports))


class QValueParseTest(unittest.TestCase):
    def test_valid_qvalues(self):
        for text, expected in [
            ("0", 0.0), ("0.", 0.0), ("0.0", 0.0), ("0.1", 0.1),
            ("0.12", 0.12), ("0.123", 0.123), ("0.000", 0.0),
            ("1", 1.0), ("1.", 1.0), ("1.0", 1.0), ("1.00", 1.0),
            ("1.000", 1.0), ("  0.25  ", 0.25),
        ]:
            self.assertEqual(parse_qvalue(text), expected, text)

    def test_invalid_qvalues(self):
        # Strict grammar rejects out-of-range / too-many-fraction digits /
        # non-zero trailing digits for q=1 and non-numeric junk.
        for text in ["1.5", "0.1234", "1.01", "1.001", "2", "-0.1",
                     "nan", "inf", "NaN", "", "abc", "0.12345", "q=0.5"]:
            self.assertIsNone(parse_qvalue(text), repr(text))

    def test_non_string(self):
        self.assertIsNone(parse_qvalue(None))
        self.assertIsNone(parse_qvalue(1.0))


class AcceptParsingTest(unittest.TestCase):
    def test_missing_and_blank_header_is_wildcard(self):
        for header in (None, "", "   "):
            parsed = parse_accept(header)
            self.assertEqual(len(parsed), 1)
            self.assertEqual((parsed[0]["type"], parsed[0]["subtype"]),
                             ("*", "*"))
            self.assertEqual(parsed[0]["q"], 1.0)

    def test_invalid_entries_skipped(self):
        parsed = parse_accept(
            "*/html, text/html;q=1.5, text/html;q=0.1234, "
            "text/html;q=0.5;q=0.9, text/html;q=0.2")
        # Invalid media range, two invalid qvalues and the duplicate-q entry
        # are all dropped; only the well-formed q=0.2 entry survives.
        self.assertEqual([(r["q"], r["param_count"]) for r in parsed],
                         [(0.2, 0)])
        # A standalone q=0.5 entry is of course retained.
        self.assertEqual(parse_accept("text/html;q=0.5")[0]["q"], 0.5)

    def test_quoted_comma_and_semicolon_respected(self):
        parsed = parse_accept(
            'text/html;charset=UTF-8;profile="v1,v2;x";q=0.9;ext=1')
        self.assertEqual(len(parsed), 1)
        r = parsed[0]
        self.assertEqual(r["params"],
                         {"charset": "UTF-8", "profile": "v1,v2;x"})
        self.assertEqual(r["q"], 0.9)
        self.assertEqual(r["type_rank"], 2)
        self.assertEqual(r["param_count"], 2)

    def test_parameters_after_q_are_extensions(self):
        parsed = parse_accept("text/html;q=0.9;foo=bar;baz")
        self.assertEqual(parsed[0]["params"], {})
        self.assertEqual(parsed[0]["q"], 0.9)

    def test_specificity_ranks(self):
        parsed = parse_accept("*/*, text/*, text/html")
        self.assertEqual([r["type_rank"] for r in parsed], [0, 1, 2])

    def test_duplicate_media_parameter_skips_entry(self):
        parsed = parse_accept("text/html;charset=utf-8;charset=latin1;q=0.9")
        self.assertEqual(parsed, [])


class AcceptNegotiationTest(unittest.TestCase):
    VARIANTS = [
        {"id": "html_base", "content_type": "text/html; charset=utf-8"},
        {"id": "html_l2",
         "content_type": 'text/html; charset=utf-8; profile="v1,v2"'},
    ]

    def test_strict_fixture_op1_q_grammar_and_param_specificity(self):
        result = negotiate_representation(
            {"Accept": "*/html, text/html;q=1.5, text/html;q=0.1234, "
                       'text/html;charset=UTF-8;profile="v1,v2";q=0.9;ext=1, '
                       "text/html;q=0.5"},
            self.VARIANTS)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["selected"], "html_l2")
        self.assertEqual(result["quality"]["accept"], 0.9)
        self.assertEqual(result["quality"]["combined"], 0.9)
        self.assertEqual(result["vary"], ["Accept"])

    def test_q0_on_more_specific_range_overrides_wildcards(self):
        variants = [
            {"id": "html_doc", "content_type": "text/html",
             "encoding": "gzip", "language": "en"},
            {"id": "text_plain", "content_type": "text/plain",
             "encoding": "identity", "language": "zh-Hans"},
        ]
        result = negotiate_representation(
            {"Accept": "text/html;q=0, text/*;q=0.9, */*;q=0.5"},
            variants)
        self.assertEqual(result["selected"], "text_plain")
        self.assertEqual(result["quality"]["accept"], 0.9)
        self.assertEqual(result["quality"]["combined"], 0.9)
        self.assertEqual(result["vary"],
                         ["Accept", "Accept-Encoding", "Accept-Language"])

    def test_parameter_constraints_and_charset_case(self):
        # Range requires profile; base variant lacks it -> only q=0.5 range.
        result = negotiate_representation(
            {"Accept": 'text/html;charset=UTF-8;profile="v1,v2";q=0.9, '
                       "text/html;q=0.5"},
            self.VARIANTS)
        self.assertEqual(result["selected"], "html_l2")
        self.assertEqual(result["quality"]["accept"], 0.9)

    def test_case_insensitive_media_type_and_q_name(self):
        result = negotiate_representation(
            {"ACCEPT": "TEXT/HTML;CHARSET=UTF-8;Q=0.7"},
            [{"id": "v", "content_type": "text/html; charset=utf-8"}])
        # Duplicate-case header keys are rejected at case level; direct call
        # with a single uppercase key still works because lookup is lowercased.
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["selected"], "v")
        self.assertEqual(result["quality"]["accept"], 0.7)

    def test_all_invalid_accept_entries_means_406(self):
        result = negotiate_representation(
            {"Accept": "garbage, text/html;q=1.5"},
            [{"id": "v", "content_type": "text/html"}])
        self.assertEqual(result["status"], 406)
        self.assertIsNone(result["selected"])


class AcceptEncodingTest(unittest.TestCase):
    VARIANTS = [
        {"id": "gz_var", "content_type": "application/json",
         "encoding": "gzip"},
        {"id": "plain_id", "content_type": "application/json",
         "encoding": "identity"},
    ]

    def test_implicit_identity_fallback_q_001(self):
        result = negotiate_representation(
            {"Accept-Encoding": "br;q=0.9"}, self.VARIANTS)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["selected"], "plain_id")
        self.assertEqual(result["quality"]["encoding"], 0.001)
        self.assertEqual(result["quality"]["combined"], 0.001)
        self.assertEqual(result["vary"], ["Accept-Encoding"])

    def test_explicit_identity_q0_yields_406(self):
        result = negotiate_representation(
            {"Accept-Encoding": "br;q=0.9, identity;q=0"}, self.VARIANTS)
        self.assertEqual(result["status"], 406)
        self.assertEqual(result["vary"], ["Accept-Encoding"])

    def test_empty_header_accepts_only_identity_at_q1(self):
        result = negotiate_representation(
            {"Accept-Encoding": ""}, self.VARIANTS)
        self.assertEqual(result["selected"], "plain_id")
        self.assertEqual(result["quality"]["encoding"], 1.0)

    def test_star_q0_rejects_identity(self):
        result = negotiate_representation(
            {"Accept-Encoding": "*;q=0"},
            [{"id": "id", "content_type": "application/json",
              "encoding": "identity"}])
        self.assertEqual(result["status"], 406)

    def test_exact_coding_overrides_star_q(self):
        result = negotiate_representation(
            {"Accept-Encoding": "*;q=0.5, gzip;q=0.9"},
            [{"id": "g", "content_type": "application/json",
              "encoding": "gzip"}])
        self.assertEqual(result["selected"], "g")
        self.assertEqual(result["quality"]["encoding"], 0.9)

    def test_malformed_entries_still_allow_identity_fallback(self):
        result = negotiate_representation(
            {"Accept-Encoding": "br;q=1.5, gzip;bad"},
            [{"id": "id", "content_type": "application/json",
              "encoding": "identity"}])
        self.assertEqual(result["selected"], "id")
        self.assertEqual(result["quality"]["encoding"], 0.001)


class AcceptLanguageTest(unittest.TestCase):
    VARIANTS = [
        {"id": "zh_cn", "content_type": "text/plain",
         "language": "zh-Hans-CN"},
        {"id": "en_us", "content_type": "text/plain",
         "language": "en-US"},
    ]

    def test_prefix_must_align_to_subtag_boundary(self):
        # zh-Ha must NOT prefix-match zh-Hans (cross-subtag partial match).
        result = negotiate_representation(
            {"Accept-Language": "zh-Ha;q=1.0, en;q=0.6"}, self.VARIANTS)
        self.assertEqual(result["selected"], "en_us")
        self.assertEqual(result["language"], "en-US")
        self.assertEqual(result["quality"]["language"], 0.6)
        self.assertEqual(result["quality"]["combined"], 0.6)

    def test_longer_prefix_q0_overrides_shorter_prefix(self):
        result = negotiate_representation(
            {"Accept-Language": "en-GB;q=0, en;q=0.9"}, self.VARIANTS)
        self.assertEqual(result["selected"], "en_us")
        self.assertEqual(result["quality"]["language"], 0.9)

    def test_valid_boundary_prefix_match(self):
        result = negotiate_representation(
            {"Accept-Language": "zh-Hans;q=0.9, en;q=0.5"}, self.VARIANTS)
        self.assertEqual(result["selected"], "zh_cn")
        self.assertEqual(result["quality"]["language"], 0.9)

    def test_longer_range_does_not_match_shorter_tag(self):
        result = negotiate_representation(
            {"Accept-Language": "zh-Hans-CN;q=1"},
            [{"id": "z", "content_type": "text/plain",
              "language": "zh-Hans"}])
        self.assertEqual(result["status"], 406)

    def test_null_language_matches_only_wildcard(self):
        null_variant = [{"id": "n", "content_type": "text/plain",
                         "language": None}]
        ok = negotiate_representation(
            {"Accept-Language": "en;q=0.9, *;q=0.1"}, null_variant)
        self.assertEqual(ok["selected"], "n")
        self.assertEqual(ok["quality"]["language"], 0.1)
        rejected = negotiate_representation(
            {"Accept-Language": "en"}, null_variant)
        self.assertEqual(rejected["status"], 406)

    def test_missing_header_accepts_all_languages(self):
        result = negotiate_representation({}, self.VARIANTS)
        self.assertEqual(result["status"], 200)
        # Equal qualities -> input index tie-break picks zh_cn first.
        self.assertEqual(result["selected"], "zh_cn")


class HttpDateParseTest(unittest.TestCase):
    def test_all_three_formats_equal_utc_seconds(self):
        imf = parse_http_date("Sun, 06 Nov 1994 08:49:37 GMT")
        rfc850 = parse_http_date("Sunday, 06-Nov-94 08:49:37 GMT")
        asctime_padded = parse_http_date("Sun Nov 06 08:49:37 1994")
        asctime_spaced = parse_http_date("Sun Nov  6 08:49:37 1994")
        self.assertEqual(imf, 784111777)
        self.assertEqual({imf, rfc850, asctime_padded, asctime_spaced},
                         {784111777})

    def test_rfc850_two_digit_year_window(self):
        self.assertEqual(parse_http_date("Thursday, 01-Jan-70 00:00:00 GMT"), 0)
        # 69 -> 2069 (not 1969).
        self.assertIsNotNone(
            parse_http_date("Wednesday, 31-Dec-69 23:59:59 GMT"))

    def test_invalid_dates(self):
        for bad in [
            "Sunday, 31-Nov-94 08:49:37 GMT",   # Nov has 30 days
            "Sun, 32 Nov 1994 08:49:37 GMT",     # day out of range
            "Sun, 06 Nov 1994 25:49:37 GMT",     # hour out of range
            "Sunday, 06-Nov-94 08:49:37",        # missing GMT
            "not a date", "", None, 12345,
        ]:
            self.assertIsNone(parse_http_date(bad), repr(bad))


class EtagAndIfRangeTest(unittest.TestCase):
    def test_parse_etag(self):
        self.assertEqual(parse_etag('"abc"'), (False, "abc"))
        self.assertEqual(parse_etag('W/"doc-v2"'), (True, "doc-v2"))
        # W/ marker is case-sensitive.
        self.assertIsNone(parse_etag('w/"doc-v2"'))
        self.assertIsNone(parse_etag("not-an-etag"))
        self.assertIsNone(parse_etag(None))

    def test_strong_comparison_rejects_any_weak_tag(self):
        self.assertFalse(evaluate_if_range('W/"x"', 'W/"x"', None))
        self.assertFalse(evaluate_if_range('"x"', 'W/"x"', None))
        self.assertFalse(evaluate_if_range('W/"x"', '"x"', None))
        self.assertTrue(evaluate_if_range('"x"', '"x"', None))
        self.assertFalse(evaluate_if_range('"x"', '"y"', None))

    def test_etag_if_range_requires_resource_etag(self):
        self.assertFalse(
            evaluate_if_range('"x"', None,
                              "Sun, 06 Nov 1994 08:49:37 GMT"))

    def test_date_if_range_requires_exact_second_equality(self):
        last = "Sun, 06 Nov 1994 08:49:37 GMT"
        self.assertTrue(evaluate_if_range(
            "Sunday, 06-Nov-94 08:49:37 GMT", None, last))
        self.assertFalse(evaluate_if_range(
            "Sun, 06 Nov 1994 08:49:38 GMT", None, last))
        self.assertFalse(evaluate_if_range(
            "Sun, 06 Nov 1994 08:49:37 GMT", None, None))

    def test_malformed_if_range_fails(self):
        self.assertFalse(evaluate_if_range("garbage", '"x"', None))
        self.assertTrue(evaluate_if_range(None, '"x"', None))


class RangeParsingTest(unittest.TestCase):
    def test_basic_span_and_unit_case_normalization(self):
        r = parse_range_header("BYTES=0-9", 100)
        self.assertEqual(r["status"], 206)
        self.assertEqual(r["content_range"], "bytes 0-9/100")
        self.assertEqual(r["ranges"][0],
                         {"start": 0, "end": 9, "length": 10,
                          "content_range": "bytes 0-9/100"})

    def test_unknown_unit_ignored(self):
        r = parse_range_header("items=0-5", 100)
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["ranges"], [])

    def test_malformed_headers_ignored(self):
        for header in ["bytes=", "bytes", "bytes=0-9,", "bytes=0-9,,1-2",
                      "bytes=nope", "bytes=0", "bytes=0-1-2", "", None,
                      "bytes=0-9;x=1"]:
            r = parse_range_header(header, 100)
            self.assertEqual(r["status"], 200, repr(header))

    def test_last_is_clamped(self):
        r = parse_range_header("bytes=0-999", 100)
        self.assertEqual(r["ranges"][0]["end"], 99)
        self.assertEqual(r["content_range"], "bytes 0-99/100")

    def test_open_ended_range(self):
        r = parse_range_header("bytes=50-", 100)
        self.assertEqual(r["ranges"][0],
                         {"start": 50, "end": 99, "length": 50,
                          "content_range": "bytes 50-99/100"})

    def test_suffix_clamped_to_resource(self):
        r = parse_range_header("bytes=-50", 30)
        self.assertEqual(r["ranges"][0],
                         {"start": 0, "end": 29, "length": 30,
                          "content_range": "bytes 0-29/30"})
        r2 = parse_range_header("bytes=-10", 30)
        self.assertEqual(r2["content_range"], "bytes 20-29/30")

    def test_empty_resource_returns_416(self):
        r = parse_range_header("bytes=0-0", 0)
        self.assertEqual(r["status"], 416)
        self.assertEqual(r["content_range"], "bytes */0")
        self.assertEqual(r["ranges"], [])
        self.assertEqual(parse_range_header("bytes=-1", 0)["status"], 416)

    def test_reversed_and_out_of_bounds_return_416(self):
        r = parse_range_header("bytes=500-400", 1000)
        self.assertEqual((r["status"], r["content_range"]),
                         (416, "bytes */1000"))
        self.assertEqual(parse_range_header("bytes=100-", 100)["status"], 416)
        self.assertEqual(parse_range_header("bytes=-0", 100)["status"], 416)
        self.assertEqual(parse_range_header("bytes=200-300", 100)["status"], 416)

    def test_merge_overlapping_and_adjacent(self):
        r = parse_range_header("bytes=20-29, 0-9, 5-15, 16-19", 100)
        self.assertEqual(r["status"], 206)
        self.assertFalse(r["multipart"])
        self.assertEqual(r["content_range"], "bytes 0-29/100")
        self.assertEqual([(x["start"], x["end"]) for x in r["ranges"]],
                         [(0, 29)])

    def test_disjoint_ranges_become_multipart_sorted(self):
        r = parse_range_header("bytes=9-10, 0-1, 6-7, 3-4", 100)
        self.assertTrue(r["multipart"])
        self.assertIsNone(r["content_range"])
        self.assertEqual([(x["start"], x["end"]) for x in r["ranges"]],
                         [(0, 1), (3, 4), (6, 7), (9, 10)])

    def test_max_ranges_count_bomb_degrades_to_200(self):
        r = parse_range_header("bytes=0-1, 3-4, 6-7, 9-10, 12-13", 100,
                               max_ranges=4)
        self.assertEqual(r["status"], 200)
        # At exactly the limit it is still served.
        ok = parse_range_header("bytes=0-1, 3-4, 6-7, 9-10", 100,
                                max_ranges=4)
        self.assertEqual(ok["status"], 206)

    def test_overlap_length_bomb_degrades_to_200(self):
        bomb = parse_range_header("bytes=0-99, 0-99, 0-99", 100)
        self.assertEqual(bomb["status"], 200)
        # Sum exactly 2*total is allowed (strictly greater trips the guard).
        boundary = parse_range_header("bytes=0-99, 0-99", 100)
        self.assertEqual(boundary["status"], 206)
        self.assertEqual(boundary["content_range"], "bytes 0-99/100")

    def test_evaluate_range_if_range_integration(self):
        resource = {"length": 500, "etag": 'W/"doc-v2"'}
        weak = evaluate_range(
            {"Range": "bytes=0-19", "If-Range": 'W/"doc-v2"'}, resource)
        self.assertEqual((weak["status"], weak["if_range_matched"]),
                         (200, False))

        good_date = evaluate_range(
            {"Range": "bytes=0-19",
             "If-Range": "Sunday, 06-Nov-94 08:49:37 GMT"},
            {"length": 500, "last_modified": "Sun, 06 Nov 1994 08:49:37 GMT"})
        self.assertEqual((good_date["status"], good_date["if_range_matched"]),
                         (206, True))
        self.assertEqual(good_date["content_range"], "bytes 0-19/500")

        skew = evaluate_range(
            {"Range": "bytes=0-19",
             "If-Range": "Sun, 06 Nov 1994 08:49:38 GMT"},
            {"length": 500, "last_modified": "Sun, 06 Nov 1994 08:49:37 GMT"})
        self.assertEqual((skew["status"], skew["if_range_matched"]),
                         (200, False))

        no_ir = evaluate_range({"Range": "bytes=0-19"},
                               {"length": 500})
        self.assertEqual(no_ir["if_range_matched"], None)
        self.assertEqual(no_ir["status"], 206)

    def test_no_range_header_ignores_if_range(self):
        out = evaluate_range({"If-Range": '"x"'},
                             {"length": 10, "etag": '"x"'})
        self.assertEqual(out["status"], 200)
        self.assertIsNone(out["if_range_matched"])

    def test_multi_valued_if_range_fails_matching(self):
        out = evaluate_range(
            {"Range": "bytes=0-9", "If-Range": ['"x"', '"y"']},
            {"length": 100, "etag": '"x"'})
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["if_range_matched"], False)

    def test_invalid_resource_length_raises(self):
        with self.assertRaises(NegotiationError):
            evaluate_range({"Range": "bytes=0-1"}, {"length": -3})
        with self.assertRaises(NegotiationError):
            evaluate_range({"Range": "bytes=0-1"}, {"length": True})


class StrictRfc9110FixtureTest(unittest.TestCase):
    """Lock the corrected behaviour of fixtures/strict_rfc9110.json."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("strict_rfc9110.json"))
        cls.results = cls.report["results"]

    def test_case_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(self.report["name"], "strict_rfc9110")
        self.assertEqual(len(self.results), 17)

    def test_op01_quality_and_param_specificity(self):
        r = self.results[0]
        self.assertEqual((r["op"], r["status"], r["selected"]),
                         ("negotiate", 200, "html_l2"))
        self.assertEqual(r["content_type"],
                         'text/html; charset=utf-8; profile="v1,v2"')
        self.assertEqual(r["quality"],
                         {"accept": 0.9, "encoding": 1.0,
                          "language": 1.0, "combined": 0.9})
        self.assertEqual(r["vary"], ["Accept"])

    def test_op02_q0_wildcard_override_and_full_vary(self):
        r = self.results[1]
        self.assertEqual((r["status"], r["selected"]), (200, "text_plain"))
        self.assertEqual(r["language"], "zh-Hans")
        self.assertEqual(r["quality"]["accept"], 0.9)
        self.assertEqual(r["vary"],
                         ["Accept", "Accept-Encoding", "Accept-Language"])

    def test_op03_identity_fallback(self):
        r = self.results[2]
        self.assertEqual((r["status"], r["selected"]), (200, "plain_id"))
        self.assertEqual(r["quality"]["encoding"], 0.001)
        self.assertEqual(r["quality"]["combined"], 0.001)

    def test_op04_explicit_identity_q0_is_406(self):
        r = self.results[3]
        self.assertEqual(r["status"], 406)
        self.assertIsNone(r["selected"])
        self.assertIsNone(r["quality"])
        self.assertEqual(r["vary"], ["Accept-Encoding"])

    def test_op05_language_subtag_boundary(self):
        r = self.results[4]
        self.assertEqual((r["status"], r["selected"]), (200, "en_us"))
        self.assertEqual(r["quality"]["language"], 0.6)
        self.assertEqual(r["quality"]["combined"], 0.6)

    def test_op06_language_q0_specificity(self):
        r = self.results[5]
        self.assertEqual((r["status"], r["selected"]), (200, "en_us"))
        self.assertEqual(r["quality"]["language"], 0.9)

    def test_op07_weak_etag_if_range_fails(self):
        r = self.results[6]
        self.assertEqual((r["op"], r["status"], r["if_range_matched"]),
                         ("range", 200, False))

    def test_op08_rfc850_date_matches(self):
        r = self.results[7]
        self.assertEqual((r["status"], r["if_range_matched"]), (206, True))
        self.assertEqual(r["content_range"], "bytes 0-19/500")

    def test_op09_one_second_date_skew_fails(self):
        r = self.results[8]
        self.assertEqual((r["status"], r["if_range_matched"]),
                         (200, False))

    def test_op10_unit_case_normalization(self):
        r = self.results[9]
        self.assertEqual(r["status"], 206)
        self.assertEqual(r["content_range"], "bytes 0-9/100")
        self.assertIsNone(r["if_range_matched"])

    def test_op11_unknown_unit_ignored(self):
        r = self.results[10]
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["ranges"], [])

    def test_op12_suffix_truncation(self):
        r = self.results[11]
        self.assertEqual(r["status"], 206)
        self.assertEqual(r["content_range"], "bytes 0-29/30")
        self.assertEqual(r["ranges"][0]["length"], 30)

    def test_op13_empty_resource_416(self):
        r = self.results[12]
        self.assertEqual((r["status"], r["content_range"]),
                         (416, "bytes */0"))

    def test_op14_overlap_merge(self):
        r = self.results[13]
        self.assertEqual(r["status"], 206)
        self.assertFalse(r["multipart"])
        self.assertEqual(r["content_range"], "bytes 0-29/100")
        self.assertEqual(r["ranges"], [
            {"start": 0, "end": 29, "length": 30,
             "content_range": "bytes 0-29/100"}])

    def test_op15_range_count_bomb(self):
        self.assertEqual(self.results[14]["status"], 200)

    def test_op16_reversed_range_416(self):
        r = self.results[15]
        self.assertEqual((r["status"], r["content_range"]),
                         (416, "bytes */1000"))

    def test_op17_dispatch_negotiation_then_merged_ranges(self):
        r = self.results[16]
        self.assertEqual(r["op"], "dispatch")
        self.assertEqual((r["status"], r["selected"]), (206, "json_br_zh"))
        self.assertEqual(r["quality"],
                         {"accept": 0.9, "encoding": 0.8,
                          "language": 0.9, "combined": 0.648})
        self.assertEqual(r["etag"], '"json-br-v3"')
        self.assertEqual(r["if_range_matched"], True)
        self.assertTrue(r["multipart"])
        self.assertIsNone(r["content_range"])
        self.assertEqual(r["ranges"], [
            {"start": 0, "end": 14, "length": 15,
             "content_range": "bytes 0-14/250"},
            {"start": 30, "end": 39, "length": 10,
             "content_range": "bytes 30-39/250"}])
        self.assertEqual(r["vary"],
                         ["Accept", "Accept-Encoding", "Accept-Language"])


class CaseSchemaValidationTest(unittest.TestCase):
    def _report(self, operations):
        return evaluate_case({"name": "invalid", "operations": operations})

    def test_duplicate_variant_id(self):
        report = self._report([{
            "op": "negotiate",
            "headers": {"Accept": "text/plain"},
            "variants": [
                {"id": "x", "content_type": "text/plain"},
                {"id": "x", "content_type": "text/html"}]}])
        self.assertFalse(report["valid"])
        self.assertIn("duplicate variant id", report["error"])
        self.assertEqual(report["results"], [])

    def test_empty_variants(self):
        report = self._report([{"op": "negotiate",
                                "headers": {}, "variants": []}])
        self.assertFalse(report["valid"])

    def test_negative_and_bool_length(self):
        for length in (-1, True, False, 1.5, "10"):
            report = self._report([{
                "op": "range",
                "headers": {"Range": "bytes=0-1"},
                "resource": {"length": length}}])
            self.assertFalse(report["valid"], f"length={length!r}")

    def test_max_ranges_must_be_positive_int(self):
        for mr in (0, -2, True, False, "4", 1.5):
            report = self._report([{
                "op": "range",
                "headers": {"Range": "bytes=0-1"},
                "resource": {"length": 10},
                "max_ranges": mr}])
            self.assertFalse(report["valid"], f"max_ranges={mr!r}")

    def test_unknown_op(self):
        report = self._report([{"op": "explode"}])
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])

    def test_duplicate_case_insensitive_headers(self):
        report = self._report([{
            "op": "negotiate",
            "headers": {"Accept": "text/plain", "accept": "text/html"},
            "variants": [{"id": "v", "content_type": "text/plain"}]}])
        self.assertFalse(report["valid"])
        self.assertIn("duplicate header name", report["error"])

    def test_bad_header_value_type(self):
        report = self._report([{
            "op": "negotiate",
            "headers": {"Accept": 123},
            "variants": [{"id": "v", "content_type": "text/plain"}]}])
        self.assertFalse(report["valid"])

    def test_dispatch_requires_length(self):
        report = self._report([{
            "op": "dispatch",
            "headers": {"Accept": "text/plain"},
            "variants": [{"id": "v", "content_type": "text/plain"}]}])
        self.assertFalse(report["valid"])
        self.assertIn("length", report["error"])

    def test_top_level_shape_errors(self):
        self.assertFalse(evaluate_case({})["valid"])
        self.assertFalse(evaluate_case({"operations": "nope"})["valid"])
        self.assertFalse(evaluate_case({"operations": []})["valid"])
        self.assertFalse(evaluate_case("not-a-dict")["valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
