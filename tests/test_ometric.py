import json
import math
import os
import subprocess
import sys
import tempfile
import unittest

from ometric import evaluate_case, parse_openmetrics
from ometric.parser import (
    MetricParseError,
    parse_help_text,
    parse_label_set,
    parse_timestamp,
    parse_value,
    strip_type_suffixes,
)


def parse(text):
    return parse_openmetrics(text)


def expect_error(text, code):
    result = parse(text)
    assert result["ok"] is False, f"expected {code}, got success: {text!r}"
    assert result["error_code"] == code, (
        f"expected {code}, got {result['error_code']}: {result['error']}"
    )
    assert result["families"] == []
    return result


class BasicOmetricTest(unittest.TestCase):
    def test_simple_counter(self):
        txt = "# TYPE up gauge\nup 1\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"])
        self.assertEqual(r["families"][0]["samples"][0]["value"], 1.0)

    def test_help_metadata(self):
        txt = "# TYPE jobs counter\n# HELP jobs Total jobs\njobs_total 5\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"])
        self.assertEqual(r["families"][0]["help"], "Total jobs")


class LineEndingAndEofTest(unittest.TestCase):
    def test_valid_payload_with_blank_lines(self):
        txt = "\n# TYPE up gauge\n\nup 1\n\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["type"], "gauge")

    def test_missing_eof_marker(self):
        expect_error("# TYPE up gauge\nup 1\n", "MISSING_EOF")

    def test_empty_text_is_missing_eof(self):
        expect_error("", "MISSING_EOF")

    def test_crlf_line_endings_rejected(self):
        expect_error("# TYPE up gauge\r\nup 1\r\n# EOF\r\n", "INVALID_LINE_ENDING")

    def test_lone_cr_rejected(self):
        expect_error("# TYPE up gauge\nup 1\r\n# EOF\n", "INVALID_LINE_ENDING")

    def test_missing_trailing_newline(self):
        expect_error("# TYPE up gauge\nup 1\n# EOF", "INVALID_LINE_ENDING")

    def test_trailing_line_after_eof(self):
        expect_error(
            "# TYPE up gauge\nup 1\n# EOF\nup 2\n", "TRAILING_AFTER_EOF"
        )

    def test_blank_line_after_eof_is_trailing(self):
        expect_error("# TYPE up gauge\nup 1\n# EOF\n\n", "TRAILING_AFTER_EOF")

    def test_eof_with_trailing_space_is_not_eof(self):
        expect_error("# TYPE up gauge\nup 1\n# EOF \n", "MISSING_EOF")


class LabelAndEscapeTest(unittest.TestCase):
    def test_quoted_labels_and_order(self):
        txt = '# TYPE up gauge\nup{b="2",a="1"} 1\n# EOF\n'
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(
            list(r["families"][0]["samples"][0]["labels"].keys()), ["b", "a"]
        )
        self.assertEqual(r["families"][0]["samples"][0]["labels"], {"b": "2", "a": "1"})

    def test_escape_sequences_in_labels(self):
        txt = '# TYPE up gauge\nup{path="C:\\\\dir",msg="a\\"b\\nc"} 1\n# EOF\n'
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        labels = r["families"][0]["samples"][0]["labels"]
        self.assertEqual(labels["path"], "C:\\dir")
        self.assertEqual(labels["msg"], 'a"b\nc')

    def test_invalid_escape_in_label(self):
        expect_error('# TYPE up gauge\nup{a="x\\ty"} 1\n# EOF\n', "INVALID_ESCAPE")

    def test_dangling_backslash_in_label(self):
        # The value ends on a bare backslash with no closing quote.
        text = '# TYPE up gauge\nup{a="x' + "\\" + "\n# EOF\n"
        expect_error(text, "INVALID_ESCAPE")

    def test_unterminated_label_value(self):
        expect_error('# TYPE up gauge\nup{a="x} 1\n# EOF\n', "SYNTAX_ERROR")

    def test_duplicate_label(self):
        expect_error(
            '# TYPE up gauge\nup{a="1",a="2"} 1\n# EOF\n', "DUPLICATE_LABEL"
        )

    def test_dangling_comma(self):
        expect_error('# TYPE up gauge\nup{a="1",} 1\n# EOF\n', "SYNTAX_ERROR")

    def test_empty_label_set_is_valid(self):
        txt = "# TYPE up gauge\nup{} 1\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["samples"][0]["labels"], {})

    def test_invalid_label_name(self):
        expect_error('# TYPE up gauge\nup{1a="x"} 1\n# EOF\n', "SYNTAX_ERROR")

    def test_help_text_unescaped(self):
        txt = (
            "# TYPE up gauge\n"
            '# HELP up line1\\nline2 with \\"quote\\" and backslash \\\\\n'
            "up 1\n# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(
            r["families"][0]["help"], 'line1\nline2 with "quote" and backslash \\'
        )

    def test_metadata_only_histogram_is_accepted(self):
        txt = "# TYPE req histogram\n# HELP req latency\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["samples"], [])

    def test_invalid_escape_in_help(self):
        expect_error("# TYPE up gauge\n# HELP up bad \\t escape\n# EOF\n", "INVALID_ESCAPE")


class ValueAndTimestampTest(unittest.TestCase):
    def _single_value(self, token):
        r = parse(f"# TYPE up gauge\nup {token}\n# EOF\n")
        self.assertTrue(r["ok"], r["error"])
        return r["families"][0]["samples"][0]["value"]

    def test_scientific_notation(self):
        self.assertEqual(self._single_value("1.5e3"), 1500.0)
        self.assertEqual(self._single_value("-2E-2"), -0.02)
        self.assertEqual(self._single_value("1e+10"), 1e10)

    def test_decimal_variants(self):
        self.assertEqual(self._single_value("1."), 1.0)
        self.assertEqual(self._single_value(".5"), 0.5)
        self.assertEqual(self._single_value("0"), 0.0)
        self.assertEqual(self._single_value("-0.0"), -0.0)

    def test_special_floats(self):
        # Internal representation uses IEEE floats; the output contract
        # (string encoding) is covered separately below.
        self.assertTrue(math.isnan(parse_value("NaN")))
        self.assertEqual(parse_value("Inf"), math.inf)
        self.assertEqual(parse_value("+Inf"), math.inf)
        self.assertEqual(parse_value("-Inf"), -math.inf)

    def test_special_floats_serialize_as_strings(self):
        for token, expected in [
            ("NaN", "NaN"),
            ("Inf", "+Inf"),
            ("+Inf", "+Inf"),
            ("-Inf", "-Inf"),
        ]:
            r = parse(f"# TYPE up gauge\nup {token}\n# EOF\n")
            self.assertEqual(r["families"][0]["samples"][0]["value"], expected)

    def test_invalid_numbers(self):
        for token in ("1e", ".", "0x10", "1.2.3", "++1", "nan", "inf"):
            expect_error(
                f"# TYPE up gauge\nup {token}\n# EOF\n", "SYNTAX_ERROR"
            )

    def test_timestamp_parsed_as_float(self):
        r = parse("# TYPE up gauge\nup 1 1590000000000\n# EOF\n")
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["samples"][0]["timestamp"], 1590000000000.0)

    def test_invalid_timestamp(self):
        expect_error("# TYPE up gauge\nup 1 1.5\n# EOF\n", "INVALID_TIMESTAMP")
        expect_error("# TYPE up gauge\nup 1 -5\n# EOF\n", "INVALID_TIMESTAMP")
        expect_error("# TYPE up gauge\nup 1 abc\n# EOF\n", "INVALID_TIMESTAMP")

    def test_monotonic_timestamps_same_timeline(self):
        txt = (
            "# TYPE up gauge\n"
            'up{job="a"} 1 1000\n'
            'up{job="a"} 2 2000\n'
            'up{job="b"} 9 1500\n'
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])

    def test_equal_timestamps_rejected(self):
        expect_error(
            "# TYPE up gauge\nup 1 1000\nup 2 1000\n# EOF\n",
            "OUT_OF_ORDER_TIMESTAMP",
        )

    def test_decreasing_timestamps_rejected(self):
        expect_error(
            "# TYPE up gauge\nup 1 2000\nup 2 1000\n# EOF\n",
            "OUT_OF_ORDER_TIMESTAMP",
        )

    def test_samples_without_timestamps_are_unconstrained(self):
        txt = "# TYPE up gauge\nup 5\nup 3\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])


class MetadataTest(unittest.TestCase):
    def test_duplicate_type(self):
        expect_error(
            "# TYPE up gauge\n# TYPE up gauge\nup 1\n# EOF\n",
            "DUPLICATE_METADATA",
        )

    def test_duplicate_help_and_unit(self):
        expect_error(
            "# TYPE up gauge\n# HELP up a\n# HELP up b\nup 1\n# EOF\n",
            "DUPLICATE_METADATA",
        )
        expect_error(
            "# TYPE x_seconds gauge\n# UNIT x_seconds seconds\n"
            "# UNIT x_seconds seconds\nx_seconds 1\n# EOF\n",
            "DUPLICATE_METADATA",
        )

    def test_metadata_after_sample_rejected(self):
        expect_error(
            "# TYPE up gauge\nup 1\n# HELP up late\n# EOF\n",
            "METADATA_AFTER_SAMPLE",
        )
        expect_error(
            "# TYPE x_seconds gauge\nx_seconds 1\n# UNIT x_seconds seconds\n# EOF\n",
            "METADATA_AFTER_SAMPLE",
        )

    def test_metadata_for_unknown_family_creates_family(self):
        r = parse("# HELP up Just help\n# EOF\n")
        self.assertTrue(r["ok"], r["error"])
        fam = r["families"][0]
        self.assertEqual(fam["name"], "up")
        self.assertEqual(fam["type"], "unknown")
        self.assertEqual(fam["help"], "Just help")

    def test_unit_suffix_match(self):
        txt = (
            "# TYPE rpc_seconds counter\n"
            "# UNIT rpc_seconds seconds\n"
            "rpc_seconds_total 3\n# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["unit"], "seconds")

    def test_unit_suffix_mismatch(self):
        expect_error(
            "# TYPE rpc_ms counter\n# UNIT rpc_ms seconds\nrpc_ms_total 1\n# EOF\n",
            "UNIT_SUFFIX_MISMATCH",
        )

    def test_unknown_metric_type(self):
        expect_error("# TYPE up magic\nup 1\n# EOF\n", "SYNTAX_ERROR")

    def test_bad_metadata_line(self):
        expect_error("# TYPE up\n# EOF\n", "SYNTAX_ERROR")
        expect_error("# UNKNOWN up 1\n# EOF\n", "SYNTAX_ERROR")


class CounterTest(unittest.TestCase):
    def test_counter_requires_total_suffix(self):
        expect_error("# TYPE jobs counter\njobs 5\n# EOF\n", "INVALID_SUFFIX")

    def test_counter_created_series_allowed(self):
        txt = "# TYPE jobs counter\njobs_total 5\njobs_created 100\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(len(r["families"][0]["samples"]), 2)

    def test_negative_counter_rejected(self):
        expect_error(
            "# TYPE jobs counter\njobs_total -1\n# EOF\n", "NEGATIVE_COUNTER"
        )

    def test_nan_counter_allowed(self):
        txt = "# TYPE jobs counter\njobs_total NaN\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["samples"][0]["value"], "NaN")

    def test_prometheus_style_total_family_name_tolerated(self):
        txt = "# TYPE jobs_total counter\njobs_total 7\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["name"], "jobs_total")

    def test_counter_wrong_suffix_rejected(self):
        expect_error(
            "# TYPE jobs counter\njobs_bucket 1\n# EOF\n", "INVALID_SUFFIX"
        )


class HistogramTest(unittest.TestCase):
    VALID = (
        "# TYPE lat histogram\n"
        'lat_bucket{le="0.1"} 2\n'
        'lat_bucket{le="0.5"} 5\n'
        'lat_bucket{le="+Inf"} 6\n'
        "lat_sum 1.45\n"
        "lat_count 6\n"
        "# EOF\n"
    )

    def test_valid_histogram(self):
        r = parse(self.VALID)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(len(r["families"][0]["samples"]), 5)

    def test_valid_histogram_unordered_buckets(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{le="+Inf"} 6\n'
            'lat_bucket{le="0.1"} 2\n'
            'lat_bucket{le="0.5"} 5\n'
            "lat_count 6\nlat_sum 1.45\n# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])

    def test_missing_inf_bucket(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{le="0.1"} 2\nlat_count 2\nlat_sum 0.1\n# EOF\n'
        )
        expect_error(txt, "MISSING_INF_BUCKET")

    def test_non_monotonic_bucket(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{le="0.1"} 4\n'
            'lat_bucket{le="0.5"} 3\n'
            'lat_bucket{le="+Inf"} 5\n'
            "lat_count 5\n# EOF\n"
        )
        expect_error(txt, "NON_MONOTONIC_BUCKET")

    def test_duplicate_bucket(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{le="0.1"} 2\n'
            'lat_bucket{le="0.1"} 2\n'
            'lat_bucket{le="+Inf"} 2\n'
            "lat_count 2\n# EOF\n"
        )
        expect_error(txt, "DUPLICATE_BUCKET")

    def test_count_must_match_inf_bucket(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{le="+Inf"} 6\nlat_count 5\n# EOF\n'
        )
        expect_error(txt, "HISTOGRAM_COUNT_MISMATCH")

    def test_missing_count_sample(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{le="+Inf"} 6\nlat_sum 1.0\n# EOF\n'
        )
        expect_error(txt, "HISTOGRAM_COUNT_MISMATCH")

    def test_bucket_requires_le_label(self):
        expect_error(
            "# TYPE lat histogram\nlat_bucket 1\n# EOF\n", "SYNTAX_ERROR"
        )

    def test_le_label_forbidden_on_non_bucket(self):
        expect_error(
            '# TYPE lat histogram\nlat_count{le="0.1"} 1\n# EOF\n',
            "SYNTAX_ERROR",
        )

    def test_grouped_buckets_validated_independently(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{route="/a",le="0.5"} 1\n'
            'lat_bucket{route="/a",le="+Inf"} 1\n'
            'lat_count{route="/a"} 1\n'
            'lat_bucket{route="/b",le="0.5"} 2\n'
            'lat_bucket{route="/b",le="+Inf"} 3\n'
            'lat_count{route="/b"} 3\n'
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])

    def test_grouped_buckets_one_group_missing_inf(self):
        txt = (
            "# TYPE lat histogram\n"
            'lat_bucket{route="/a",le="+Inf"} 1\n'
            'lat_count{route="/a"} 1\n'
            'lat_bucket{route="/b",le="0.5"} 2\n'
            "# EOF\n"
        )
        expect_error(txt, "MISSING_INF_BUCKET")

    def test_gaugehistogram_allows_decreasing_buckets(self):
        txt = (
            "# TYPE gh gaugehistogram\n"
            'gh_bucket{le="0.1"} 4\n'
            'gh_bucket{le="0.5"} 3\n'
            'gh_bucket{le="+Inf"} 5\n'
            "gh_gcount 5\n"
            "gh_gsum -2.0\n"
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])

    def test_gaugehistogram_gcount_must_match_inf(self):
        txt = (
            "# TYPE gh gaugehistogram\n"
            'gh_bucket{le="+Inf"} 5\ngh_gcount 4\n# EOF\n'
        )
        expect_error(txt, "HISTOGRAM_COUNT_MISMATCH")

    def test_histogram_with_unit_suffixes(self):
        txt = (
            "# TYPE req_seconds histogram\n"
            "# UNIT req_seconds seconds\n"
            'req_seconds_bucket{le="0.1"} 1\n'
            'req_seconds_bucket{le="+Inf"} 1\n'
            "req_seconds_sum 0.1\n"
            "req_seconds_count 1\n"
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])


class SummaryTest(unittest.TestCase):
    def test_valid_summary_with_quantile_points(self):
        txt = (
            "# TYPE rpc summary\n"
            "rpc_count 3\n"
            "rpc_sum 0.7\n"
            'rpc{quantile="0.5"} 0.2\n'
            'rpc{quantile="0.99"} 0.6\n'
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(len(r["families"][0]["samples"]), 4)

    def test_summary_bare_name_needs_quantile_label(self):
        expect_error("# TYPE rpc summary\nrpc 0.2\n# EOF\n", "INVALID_SUFFIX")

    def test_summary_created_series(self):
        txt = "# TYPE rpc summary\nrpc_created 0\nrpc_count 0\nrpc_sum 0\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(
            [s["name"] for s in r["families"][0]["samples"]],
            ["rpc_created", "rpc_count", "rpc_sum"],
        )

    def test_summary_rejects_total_suffix(self):
        expect_error(
            "# TYPE rpc summary\nrpc_total 1\n# EOF\n", "INVALID_SUFFIX"
        )


class StatesetAndInfoTest(unittest.TestCase):
    def test_valid_stateset(self):
        txt = (
            "# TYPE feature stateset\n"
            'feature{feature="alpha"} 1\n'
            'feature{feature="beta"} 0\n'
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])

    def test_stateset_requires_state_label(self):
        expect_error(
            '# TYPE feature stateset\nfeature{other="x"} 1\n# EOF\n',
            "INVALID_STATESET",
        )

    def test_stateset_value_must_be_boolean(self):
        expect_error(
            '# TYPE feature stateset\nfeature{feature="alpha"} 2\n# EOF\n',
            "INVALID_STATESET",
        )

    def test_valid_info(self):
        txt = '# TYPE build info\nbuild_info{version="1.2.3"} 1\n# EOF\n'
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])

    def test_info_requires_info_suffix(self):
        expect_error(
            '# TYPE build info\nbuild{version="1.2.3"} 1\n# EOF\n',
            "INVALID_SUFFIX",
        )

    def test_info_value_must_be_one(self):
        expect_error(
            '# TYPE build info\nbuild_info{version="x"} 0\n# EOF\n',
            "INVALID_INFO",
        )


class UnknownFamilyAndOutputContractTest(unittest.TestCase):
    def test_undeclared_sample_gets_unknown_family(self):
        r = parse("temperature 42\n# EOF\n")
        self.assertTrue(r["ok"], r["error"])
        fam = r["families"][0]
        self.assertEqual(fam["name"], "temperature")
        self.assertEqual(fam["type"], "unknown")
        self.assertEqual(fam["help"], "")
        self.assertEqual(fam["unit"], "")
        self.assertEqual(fam["samples"][0]["timestamp"], None)
        self.assertEqual(fam["samples"][0]["labels"], {})

    def test_family_and_sample_encounter_order_retained(self):
        txt = (
            "zeta 1\n"
            "# TYPE alpha gauge\nalpha 2\n"
            "zeta 3\n"
            "# EOF\n"
        )
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual([f["name"] for f in r["families"]], ["zeta", "alpha"])
        self.assertEqual(
            [s["value"] for s in r["families"][0]["samples"]], [1.0, 3.0]
        )

    def test_result_contract_fields(self):
        r = parse("# TYPE up gauge\nup 1\n# EOF\n")
        self.assertEqual(
            set(r.keys()), {"ok", "error_code", "error", "families"}
        )
        self.assertEqual(
            set(r["families"][0].keys()),
            {"name", "type", "help", "unit", "samples"},
        )

    def test_gauge_accepts_negative_and_special_values(self):
        txt = "# TYPE t gauge\nt -3.5\nt -Inf\n# EOF\n"
        r = parse(txt)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["families"][0]["samples"][1]["value"], "-Inf")


class ParserPrimitiveTest(unittest.TestCase):
    def test_parse_value_special_and_numbers(self):
        self.assertTrue(math.isnan(parse_value("NaN")))
        self.assertEqual(parse_value("+Inf"), math.inf)
        self.assertEqual(parse_value("-Inf"), -math.inf)
        self.assertEqual(parse_value("1e3"), 1000.0)
        with self.assertRaises(MetricParseError) as ctx:
            parse_value("nope")
        self.assertEqual(ctx.exception.code, "SYNTAX_ERROR")

    def test_parse_timestamp(self):
        self.assertEqual(parse_timestamp("123"), 123.0)
        with self.assertRaises(MetricParseError) as ctx:
            parse_timestamp("1.2")
        self.assertEqual(ctx.exception.code, "INVALID_TIMESTAMP")

    def test_parse_label_set_helper(self):
        text = '{a="1",b="x\\"y"}rest'
        labels, pos = parse_label_set(text, 0)
        self.assertEqual(labels, {"a": "1", "b": 'x"y'})
        self.assertEqual(text[pos:], "rest")

    def test_parse_help_text_helper(self):
        self.assertEqual(parse_help_text("a\\nb\\\\c"), "a\nb\\c")

    def test_strip_type_suffixes(self):
        self.assertEqual(strip_type_suffixes("rpc_seconds_bucket"), "rpc_seconds")
        self.assertEqual(strip_type_suffixes("jobs_total_created"), "jobs")
        self.assertEqual(strip_type_suffixes("plain"), "plain")


class EvaluateCaseSchemaTest(unittest.TestCase):
    def test_valid_case_aggregates_results(self):
        case = {
            "name": "case1",
            "operations": [
                {"op": "parse", "text": "# TYPE up gauge\nup 1\n# EOF\n"},
                {"op": "parse", "text": "bad\n"},
            ],
        }
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["name"], "case1")
        self.assertTrue(report["results"][0]["ok"])
        self.assertFalse(report["results"][1]["ok"])
        self.assertEqual(report["results"][1]["error_code"], "MISSING_EOF")

    def test_non_dict_case(self):
        report = evaluate_case([])
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])

    def test_operations_must_be_list(self):
        report = evaluate_case({"operations": "nope"})
        self.assertFalse(report["valid"])

    def test_unknown_op_is_schema_error(self):
        report = evaluate_case({"operations": [{"op": "frobnicate"}]})
        self.assertFalse(report["valid"])

    def test_non_string_text_is_schema_error(self):
        report = evaluate_case({"operations": [{"op": "parse", "text": 4}]})
        self.assertFalse(report["valid"])

    def test_default_name(self):
        report = evaluate_case({"operations": []}, default_name="stem")
        self.assertEqual(report["name"], "stem")


class CliSmokeTest(unittest.TestCase):
    def test_cli_exit_codes_and_strict_json(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        fixture = os.path.join(repo_root, "fixtures", "basic_openmetrics.json")
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(repo_root, "ometric_check.py"), fixture],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('"valid": true', proc.stdout)

    def test_cli_without_arguments_returns_2(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(repo_root, "ometric_check.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)

    def test_parse_failure_keeps_case_valid_and_exit_zero(self):
        case = {
            "name": "failing",
            "operations": [
                {"op": "parse", "text": "# TYPE x counter\nx_total -1\n# EOF\n"}
            ],
        }
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as handle:
            json.dump(case, handle)
            path = handle.name
        try:
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            proc = subprocess.run(
                [sys.executable, "-B", os.path.join(repo_root, "ometric_check.py"), path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn('"valid": true', proc.stdout)
            self.assertIn("NEGATIVE_COUNTER", proc.stdout)
        finally:
            os.unlink(path)

    def test_schema_failure_forces_exit_one(self):
        case = {"name": "broken", "operations": [{"op": "frobnicate"}]}
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as handle:
            json.dump(case, handle)
            path = handle.name
        try:
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            proc = subprocess.run(
                [sys.executable, "-B", os.path.join(repo_root, "ometric_check.py"), path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn('"valid": false', proc.stdout)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
