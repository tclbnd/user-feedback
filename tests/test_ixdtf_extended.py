"""Coverage for the completed RFC 9557 parsing / disambiguation behaviour.

The expected UTC instants for the DST and offset-policy tables were
cross-checked against a Temporal implementation (JavaScriptCore's built-in
Temporal) for the same inputs and options.
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ixdtf import evaluate_case  # noqa: E402
from ixdtf.parse import IxdtfError, Reject, parse  # noqa: E402
import ixdtf_check  # noqa: E402

FIXTURES = ROOT / "fixtures"


def parse_ok(text, **kwargs):
    return parse(text, **kwargs)


def assert_reject(testcase, text, code, **kwargs):
    with testcase.assertRaises(Reject) as ctx:
        parse(text, **kwargs)
    testcase.assertEqual(ctx.exception.code, code,
                         f"{text!r} raised {ctx.exception.code!r}, expected {code}")


class LeapYearTest(unittest.TestCase):
    def test_gregorian_leap_rule(self):
        # 1900 is a century year not divisible by 400 -> not a leap year.
        assert_reject(self, "1900-02-29T12:00:00Z", "INVALID_DATE")
        # 2000 is divisible by 400 -> leap.
        out = parse_ok("2000-02-29T12:00:00Z")
        self.assertEqual(out["utc"], "2000-02-29T12:00:00Z")
        self.assertTrue(out["offset_known"])
        # Ordinary leap years and non-leap years.
        self.assertEqual(parse_ok("2024-02-29T12:00:00Z")["utc"],
                         "2024-02-29T12:00:00Z")
        assert_reject(self, "1999-02-29T12:00:00Z", "INVALID_DATE")
        assert_reject(self, "2023-02-29T12:00:00Z", "INVALID_DATE")
        # Year zero is outside the supported 0001..9999 range.
        assert_reject(self, "0000-01-01T00:00:00Z", "INVALID_DATE")
        self.assertEqual(parse_ok("0001-01-01T00:00:00Z")["utc"],
                         "0001-01-01T00:00:00Z")

    def test_leap_second_is_clamped_to_59(self):
        out = parse_ok("2024-12-31T23:59:60Z")
        self.assertEqual(out["utc"], "2024-12-31T23:59:59Z")
        out = parse_ok("2024-12-31T23:59:60.5Z")
        self.assertEqual(out["utc"], "2024-12-31T23:59:59.5Z")


class StrictFixtureTest(unittest.TestCase):
    """The shipped strict_ixdtf.json exercises every headline fix."""

    def setUp(self):
        self.report = evaluate_case(
            json.loads((FIXTURES / "strict_ixdtf.json").read_text(encoding="utf-8")))
        self.results = self.report["results"]

    def test_report_is_file_level_valid(self):
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.results), 7)

    def test_minus_zero_zero_with_zone_is_mismatch_by_default(self):
        r = self.results[0]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "OFFSET_MISMATCH")
        self.assertEqual(r["input"], "2024-01-15T10:00:00-00:00[Europe/Paris]")

    def test_critical_unknown_tag_rejected(self):
        self.assertEqual(self.results[1]["error_code"], "UNKNOWN_CRITICAL")

    def test_duplicate_critical_calendar_conflicts(self):
        r = self.results[2]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "CALENDAR_CONFLICT")

    def test_nonexistent_time_earlier(self):
        r = self.results[3]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["utc"], "2024-03-10T06:30:00Z")
        self.assertEqual(r["local_offset"], "-05:00")
        self.assertTrue(r["offset_known"])
        self.assertEqual(r["time_zone"], "America/New_York")
        self.assertIsNone(r["calendar"])

    def test_overlap_prefer_matches_text_offset(self):
        r = self.results[4]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["utc"], "2024-11-03T06:30:00Z")
        self.assertEqual(r["local_offset"], "-05:00")
        self.assertEqual(r["time_zone"], "America/New_York")

    def test_leap_day_results(self):
        self.assertEqual(self.results[5]["error_code"], "INVALID_DATE")
        r = self.results[6]
        self.assertTrue(r["ok"])
        self.assertEqual(r["utc"], "2000-02-29T12:00:00Z")
        self.assertEqual(r["local_offset"], "+00:00")
        self.assertIsNone(r["time_zone"])
        self.assertIsNone(r["calendar"])


class AnnotationRulesTest(unittest.TestCase):
    def test_unknown_non_critical_tag_is_ignored(self):
        out = parse_ok("2024-01-15T10:00:00Z[foo=bar]")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")
        self.assertIsNone(out["calendar"])

    def test_unknown_critical_tag_is_rejected(self):
        assert_reject(self, "2024-01-15T10:00:00Z[!foo=bar]", "UNKNOWN_CRITICAL")
        assert_reject(self, "2024-01-15T10:00:00Z[foo=bar][!baz=qux]",
                      "UNKNOWN_CRITICAL")

    def test_critical_known_calendar_tag_is_accepted(self):
        out = parse_ok("2024-01-15T10:00:00Z[!u-ca=iso8601]")
        self.assertEqual(out["calendar"], "iso8601")

    def test_duplicate_calendar_non_critical_takes_first(self):
        out = parse_ok("2024-01-15T10:00:00Z[u-ca=hebrew][u-ca=iso8601]")
        self.assertEqual(out["calendar"], "hebrew")
        out = parse_ok(
            "2024-01-15T10:00:00-05:00[America/New_York]"
            "[u-ca=hebrew][u-ca=iso8601][u-ca=gregory]")
        self.assertEqual(out["calendar"], "hebrew")

    def test_duplicate_calendar_equal_values_ok(self):
        out = parse_ok("2024-01-15T10:00:00Z[u-ca=gregory][u-ca=gregory]")
        self.assertEqual(out["calendar"], "gregory")

    def test_duplicate_conflicting_critical_calendar_is_conflict(self):
        assert_reject(
            self, "2024-01-15T10:00:00Z[u-ca=hebrew][!u-ca=iso8601]",
            "CALENDAR_CONFLICT")
        assert_reject(
            self, "2024-01-15T10:00:00Z[!u-ca=hebrew][u-ca=iso8601]",
            "CALENDAR_CONFLICT")

    def test_unknown_time_zone(self):
        assert_reject(self, "2024-01-15T10:00:00Z[Not/AZone]", "UNKNOWN_TIME_ZONE")
        # IANA names are case-sensitive.
        assert_reject(self, "2024-01-15T10:00:00Z[utc]", "UNKNOWN_TIME_ZONE")

    def test_utc_zone_alias_and_known_iana(self):
        out = parse_ok("2024-01-15T10:00:00Z[UTC]")
        self.assertEqual(out["time_zone"], "UTC")
        self.assertEqual(out["local_offset"], "+00:00")
        out = parse_ok("2024-06-01T12:00:00.500Z[Asia/Tokyo]")
        self.assertEqual(out["utc"], "2024-06-01T12:00:00.5Z")
        self.assertEqual(out["local_offset"], "+09:00")

    def test_zone_annotation_must_be_first_bracket(self):
        assert_reject(
            self, "2024-01-15T10:00:00Z[u-ca=gregory][America/New_York]",
            "SYNTAX")

    def test_malformed_brackets_are_syntax(self):
        assert_reject(self, "2024-01-15T10:00:00Z[]", "SYNTAX")
        assert_reject(self, "2024-01-15T10:00:00Z[bad key=v]", "SYNTAX")
        assert_reject(self, "2024-01-15T10:00:00Z[!]", "SYNTAX")
        assert_reject(self, "2024-01-15T10:00:00Z[America/New York]", "SYNTAX")

    def test_error_code_precedence_critical_before_calendar(self):
        # Unknown critical tag is reported before calendar conflict.
        assert_reject(
            self, "2024-01-15T10:00:00Z[u-ca=hebrew][!u-ca=iso8601][!foo=bar]",
            "UNKNOWN_CRITICAL")


class ZeroOffsetTokenTest(unittest.TestCase):
    def test_z_is_known_utc_anchor_without_zone(self):
        out = parse_ok("2024-01-15T10:00:00Z")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")
        self.assertTrue(out["offset_known"])
        self.assertEqual(out["local_offset"], "+00:00")
        self.assertIsNone(out["time_zone"])

    def test_plus_zero_zero_is_known(self):
        out = parse_ok("2024-01-15T10:00:00+00:00")
        self.assertTrue(out["offset_known"])
        self.assertEqual(out["local_offset"], "+00:00")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")

    def test_minus_zero_zero_is_unknown_offset_marker(self):
        out = parse_ok("2024-01-15T10:00:00-00:00")
        self.assertFalse(out["offset_known"])
        self.assertIsNone(out["local_offset"])
        # Arithmetic still treats the marker as zero offset.
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")

    def test_minus_zero_zero_with_paris_policies(self):
        text = "2024-01-15T10:00:00-00:00[Europe/Paris]"
        assert_reject(self, text, "OFFSET_MISMATCH")  # default reject
        out = parse_ok(text, offset="use")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")
        self.assertEqual(out["local_offset"], "+01:00")
        out = parse_ok(text, offset="prefer")
        self.assertEqual(out["utc"], "2024-01-15T09:00:00Z")
        self.assertEqual(out["local_offset"], "+01:00")
        out = parse_ok(text, offset="ignore")
        self.assertEqual(out["utc"], "2024-01-15T09:00:00Z")
        self.assertEqual(out["local_offset"], "+01:00")

    def test_z_with_zone_is_absolute_anchor_under_every_policy(self):
        text = "2024-01-15T10:00:00Z[Europe/Paris]"
        for policy in ("reject", "use", "prefer", "ignore"):
            out = parse_ok(text, offset=policy)
            self.assertEqual(out["utc"], "2024-01-15T10:00:00Z", policy)
            self.assertEqual(out["local_offset"], "+01:00", policy)


class DstDisambiguationTest(unittest.TestCase):
    GAP = "2024-03-10T02:30:00-05:00[America/New_York]"  # spring forward 02->03
    OVERLAP = "2024-11-03T01:30:00-05:00[America/New_York]"  # fall back 02->01

    def test_gap_modes_under_ignore(self):
        expected = {
            "compatible": ("2024-03-10T07:30:00Z", "-04:00"),  # shift forward
            "earlier": ("2024-03-10T06:30:00Z", "-05:00"),       # before gap
            "later": ("2024-03-10T07:30:00Z", "-04:00"),
        }
        for mode, (utc, off) in expected.items():
            out = parse_ok(self.GAP, offset="ignore", disambiguation=mode)
            self.assertEqual(out["utc"], utc, mode)
            self.assertEqual(out["local_offset"], off, mode)
        assert_reject(self, self.GAP, "NONEXISTENT_TIME",
                      offset="ignore", disambiguation="reject")

    def test_overlap_modes_under_ignore(self):
        expected = {
            "compatible": ("2024-11-03T05:30:00Z", "-04:00"),  # first/DST occurrence
            "earlier": ("2024-11-03T05:30:00Z", "-04:00"),
            "later": ("2024-11-03T06:30:00Z", "-05:00"),
        }
        for mode, (utc, off) in expected.items():
            out = parse_ok(self.OVERLAP, offset="ignore", disambiguation=mode)
            self.assertEqual(out["utc"], utc, mode)
            self.assertEqual(out["local_offset"], off, mode)
        assert_reject(self, self.OVERLAP, "AMBIGUOUS_TIME",
                      offset="ignore", disambiguation="reject")

    def test_text_offset_selects_overlap_occurrence_under_reject(self):
        # The numeric offset matching one candidate resolves the overlap even
        # with disambiguation=reject; OFFSET_MISMATCH has precedence otherwise.
        out = parse_ok("2024-11-03T01:30:00-04:00[America/New_York]",
                       disambiguation="reject")
        self.assertEqual(out["utc"], "2024-11-03T05:30:00Z")
        self.assertEqual(out["local_offset"], "-04:00")
        out = parse_ok(self.OVERLAP, disambiguation="reject")
        self.assertEqual(out["utc"], "2024-11-03T06:30:00Z")
        self.assertEqual(out["local_offset"], "-05:00")
        assert_reject(self, "2024-11-03T01:30:00+00:00[America/New_York]",
                      "OFFSET_MISMATCH", disambiguation="reject")

    def test_southern_hemisphere_gap_and_overlap(self):
        # Sydney fall-back 2024-04-07 03:00 +11 -> 02:00 +10; 02:30 ambiguous.
        text = "2024-04-07T02:30:00+10:00[Australia/Sydney]"
        out = parse_ok(text, offset="ignore", disambiguation="compatible")
        self.assertEqual(out["utc"], "2024-04-06T15:30:00Z")
        self.assertEqual(out["local_offset"], "+11:00")
        out = parse_ok(text, offset="ignore", disambiguation="later")
        self.assertEqual(out["utc"], "2024-04-06T16:30:00Z")
        self.assertEqual(out["local_offset"], "+10:00")
        # Sydney spring-forward 2024-10-06 02:00 +10 -> 03:00 +11; 02:30 gap.
        gap = "2024-10-06T02:30:00+10:00[Australia/Sydney]"
        out = parse_ok(gap, offset="ignore", disambiguation="earlier")
        self.assertEqual(out["utc"], "2024-10-05T15:30:00Z")
        self.assertEqual(out["local_offset"], "+10:00")
        out = parse_ok(gap, offset="ignore", disambiguation="compatible")
        self.assertEqual(out["utc"], "2024-10-05T16:30:00Z")
        self.assertEqual(out["local_offset"], "+11:00")
        assert_reject(self, gap, "NONEXISTENT_TIME",
                      offset="ignore", disambiguation="reject")


class OffsetPolicyTest(unittest.TestCase):
    MISMATCH = "2024-06-01T12:00:00+09:00[America/New_York]"

    def test_reject_default(self):
        assert_reject(self, self.MISMATCH, "OFFSET_MISMATCH")
        # The second/third positional arguments are offset/disambiguation.
        with self.assertRaises(Reject) as ctx:
            parse(self.MISMATCH, "reject", "compatible")
        self.assertEqual(ctx.exception.code, "OFFSET_MISMATCH")

    def test_use_trusts_text_offset(self):
        out = parse_ok(self.MISMATCH, offset="use")
        self.assertEqual(out["utc"], "2024-06-01T03:00:00Z")
        # The zone annotation still determines the display offset.
        self.assertEqual(out["local_offset"], "-04:00")
        self.assertEqual(out["time_zone"], "America/New_York")

    def test_prefer_falls_back_to_zone_disambiguation(self):
        out = parse_ok(self.MISMATCH, offset="prefer")
        self.assertEqual(out["utc"], "2024-06-01T16:00:00Z")
        self.assertEqual(out["local_offset"], "-04:00")

    def test_ignore_discards_text_offset(self):
        out = parse_ok(self.MISMATCH, offset="ignore")
        self.assertEqual(out["utc"], "2024-06-01T16:00:00Z")
        self.assertEqual(out["local_offset"], "-04:00")

    def test_keyword_alias_offset_policy(self):
        out = parse_ok(self.MISMATCH, offset_policy="use")
        self.assertEqual(out["utc"], "2024-06-01T03:00:00Z")

    def test_critical_zone_mismatch_rejected_except_ignore(self):
        crit = "2024-06-01T12:00:00+09:00[!America/New_York]"
        for policy in ("reject", "use", "prefer"):
            assert_reject(self, crit, "OFFSET_MISMATCH", offset=policy)
        out = parse_ok(crit, offset="ignore")
        self.assertEqual(out["utc"], "2024-06-01T16:00:00Z")
        self.assertEqual(out["local_offset"], "-04:00")

    def test_critical_zone_consistent_is_accepted(self):
        out = parse_ok("2024-11-03T01:30:00-05:00[!America/New_York]")
        self.assertEqual(out["utc"], "2024-11-03T06:30:00Z")
        self.assertEqual(out["local_offset"], "-05:00")

    def test_fixed_offset_zone_annotation(self):
        text = "2024-01-15T10:00:00+00:00[-05:00]"
        assert_reject(self, text, "OFFSET_MISMATCH")  # default reject
        out = parse_ok(text, offset="use")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")
        self.assertEqual(out["local_offset"], "-05:00")
        self.assertEqual(out["time_zone"], "-05:00")
        consistent = "2024-01-15T10:00:00-05:00[-05:00]"
        out = parse_ok(consistent)
        self.assertEqual(out["utc"], "2024-01-15T15:00:00Z")
        self.assertEqual(out["local_offset"], "-05:00")


class FormattingAndSyntaxTest(unittest.TestCase):
    def test_fraction_trimming_and_preservation(self):
        out = parse_ok("2021-05-05T05:05:05.250+05:30")
        self.assertEqual(out["utc"], "2021-05-04T23:35:05.25Z")
        out = parse_ok("2024-01-15T10:00:00.123456789Z")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00.123456789Z")
        out = parse_ok("2024-01-15T10:00:00.000Z")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00Z")
        out = parse_ok("2024-01-15T10:00:00.100Z")
        self.assertEqual(out["utc"], "2024-01-15T10:00:00.1Z")

    def test_syntax_errors(self):
        assert_reject(self, "2024-01-15T10:00:00", "SYNTAX")  # offset required
        assert_reject(self, "2024-01-15 10:00:00Z", "SYNTAX")    # space separator
        assert_reject(self, "2024-01-15T10:00:00+24:00", "SYNTAX")
        assert_reject(self, "2024-01-15T10:00:00+00:60", "SYNTAX")
        assert_reject(self, "2024-01-15T10:00:00Z trailing", "SYNTAX")
        assert_reject(self, "not a date", "SYNTAX")

    def test_invalid_calendar_dates(self):
        assert_reject(self, "2024-13-01T10:00:00Z", "INVALID_DATE")
        assert_reject(self, "2024-04-31T10:00:00Z", "INVALID_DATE")
        assert_reject(self, "2024-01-15T24:00:00Z", "INVALID_DATE")
        assert_reject(self, "2024-01-15T10:60:00Z", "INVALID_DATE")
        assert_reject(self, "2024-01-15T10:00:61Z", "INVALID_DATE")

    def test_lowercase_t_and_z_accepted(self):
        out = parse_ok("2024-06-01t12:00:00.500z[Asia/Tokyo]")
        self.assertEqual(out["utc"], "2024-06-01T12:00:00.5Z")
        self.assertEqual(out["local_offset"], "+09:00")


class EvaluateCaseSchemaTest(unittest.TestCase):
    def test_payload_must_be_object(self):
        with self.assertRaises(IxdtfError):
            evaluate_case([])
        with self.assertRaises(IxdtfError):
            evaluate_case("nope")

    def test_name_and_operations(self):
        for payload in ({}, {"name": ""}, {"name": "x"},
                        {"name": "x", "operations": []},
                        {"name": "x", "operations": "nope"}):
            with self.assertRaises(IxdtfError):
                evaluate_case(payload)

    def test_operation_shape_and_options(self):
        base = {"name": "n", "operations": [{}]}
        with self.assertRaises(IxdtfError):
            evaluate_case(base)
        with self.assertRaises(IxdtfError):
            evaluate_case({"name": "n", "operations": [{"op": "other"}]})
        with self.assertRaises(IxdtfError):
            evaluate_case({"name": "n",
                           "operations": [{"op": "parse", "text": 123}]})
        with self.assertRaises(IxdtfError):
            evaluate_case({"name": "n", "operations": [
                {"op": "parse", "text": "2024-01-01T00:00:00Z", "offset": "bogus"}]})
        with self.assertRaises(IxdtfError):
            evaluate_case({"name": "n", "operations": [
                {"op": "parse", "text": "2024-01-01T00:00:00Z",
                 "disambiguation": "bogus"}]})

    def test_report_shape_and_per_result_rejection(self):
        report = evaluate_case({"name": "unit", "operations": [
            {"op": "parse", "text": "2024-01-01T00:00:00Z"},
            {"op": "parse", "text": "1900-02-29T00:00:00Z"},
        ]})
        self.assertEqual(set(report), {"name", "valid", "error", "results"})
        self.assertEqual(report["name"], "unit")
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        self.assertEqual([r["ok"] for r in report["results"]], [True, False])
        self.assertIsNone(report["results"][0]["error_code"])
        self.assertEqual(report["results"][1]["error_code"], "INVALID_DATE")
        self.assertEqual(report["results"][1]["input"], "1900-02-29T00:00:00Z")
        for key in ("op", "ok", "error_code", "input", "utc", "local_offset",
                     "offset_known", "time_zone", "calendar"):
            self.assertIn(key, report["results"][0])


class CliContractTest(unittest.TestCase):
    def _run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ixdtf_check.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_no_args_usage_and_exit_2(self):
        code, _out, err = self._run_main([])
        self.assertEqual(code, 2)
        self.assertIn("usage:", err)

    def test_valid_fixture_exit_0_json_array(self):
        code, stdout, _err = self._run_main([str(FIXTURES / "basic_ixdtf.json")])
        self.assertEqual(code, 0)
        reports = json.loads(stdout)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["file"], "basic_ixdtf.json")
        self.assertEqual(reports[0]["name"], "basic_ixdtf")
        self.assertTrue(reports[0]["valid"])
        self.assertIsNone(reports[0]["error"])
        self.assertEqual(reports[0]["results"][0]["utc"],
                         "1996-12-20T00:39:57Z")

    def test_strict_fixture_cli_exit_0(self):
        code, stdout, _err = self._run_main([str(FIXTURES / "strict_ixdtf.json")])
        self.assertEqual(code, 0)
        reports = json.loads(stdout)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["results"]), 7)

    def test_missing_file_exit_1(self):
        missing = ROOT / ".ixdtf-test-missing.json"
        if missing.exists():
            missing.unlink()
        try:
            code, stdout, _ = self._run_main([str(missing)])
            self.assertEqual(code, 1)
            report = json.loads(stdout)[0]
            self.assertFalse(report["valid"])
            self.assertIsNone(report["results"])
            self.assertTrue(report["error"])
        finally:
            if missing.exists():
                missing.unlink()

    def test_bad_json_exit_1(self):
        bad = ROOT / ".ixdtf-test-bad.json"
        try:
            bad.write_text("{oops", encoding="utf-8")
            code, stdout, _ = self._run_main([str(bad)])
            self.assertEqual(code, 1)
            report = json.loads(stdout)[0]
            self.assertFalse(report["valid"])
            self.assertIsNone(report["results"])
        finally:
            if bad.exists():
                bad.unlink()

    def test_multiple_files_produce_array_in_order(self):
        code, stdout, _ = self._run_main([
            str(FIXTURES / "basic_ixdtf.json"),
            str(FIXTURES / "strict_ixdtf.json"),
        ])
        self.assertEqual(code, 0)
        reports = json.loads(stdout)
        self.assertEqual([r["file"] for r in reports],
                         ["basic_ixdtf.json", "strict_ixdtf.json"])
        self.assertTrue(all(r["valid"] for r in reports))


if __name__ == "__main__":
    unittest.main()
