"""Basic unit tests for csvsel."""
import json
import unittest
from pathlib import Path

from csvsel import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCsvSelTest(unittest.TestCase):
    def test_basic_parse_and_select(self):
        case = json.loads((ROOT / "fixtures/basic_csv.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["header"], ["id", "name", "score"])
        self.assertEqual(r[0]["row_count"], 2)
        self.assertEqual(r[1]["selected_rows"], [1, 2])
        self.assertEqual(r[2]["selected_cols"], [1, 2])

    def test_basic_export_and_pipeline(self):
        case = json.loads((ROOT / "fixtures/basic_csv.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[3]["csv"], "id,name\r\n1,alice\r\n")
        self.assertEqual(r[4]["csv"], "id,name,score\r\n1,alice,95\r\n")


"""Unit tests for csvsel.

Covers the legacy basic fixture contract plus the full RFC 4180 streaming
kernel, RFC 7111 fragment selector semantics and formula-injection-safe
RFC 4180 export described in README.md.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from csvsel import (
    CsvSpecError,
    evaluate_case,
    export_csv,
    parse_csv,
    parse_fragment,
    run_pipeline,
    sanitize_cell,
    select_csv,
)
from csvsel.parser import StreamingCsvParser

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

BASIC_CASE = json.loads((FIXTURES / "basic_csv.json").read_text(encoding="utf-8"))
STRICT_CASE = json.loads((FIXTURES / "strict_rfc4180_7111.json").read_text(encoding="utf-8"))

BOM = "﻿"  # UTF-8 BOM character used in streaming tests


class BasicCsvSelTest(unittest.TestCase):
    def test_basic_parse_and_select(self):
        case = json.loads((ROOT / "fixtures/basic_csv.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["header"], ["id", "name", "score"])
        self.assertEqual(r[0]["row_count"], 2)
        self.assertEqual(r[1]["selected_rows"], [1, 2])
        self.assertEqual(r[2]["selected_cols"], [1, 2])

    def test_basic_export_and_pipeline(self):
        case = json.loads((ROOT / "fixtures/basic_csv.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[3]["csv"], "id,name\r\n1,alice\r\n")
        self.assertEqual(r[4]["csv"], "id,name,score\r\n1,alice,95\r\n")


class StrictFixtureContractTest(unittest.TestCase):
    """Exact expectations for fixtures/strict_rfc4180_7111.json."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(STRICT_CASE)
        cls.ops = cls.report["results"]

    def test_case_remains_schema_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(len(self.ops), 12)

    def test_op0_streaming_multiline_quoted_with_bom(self):
        op = self.ops[0]
        self.assertEqual(op["op"], "parse")
        self.assertTrue(op["ok"])
        self.assertTrue(op["bom_stripped"])
        self.assertIsNone(op["error_code"])
        self.assertEqual(op["header"], ["id", "note", "status"])
        self.assertEqual(
            op["rows"],
            [
                ["1", 'a, "b"\r\nc', "ok"],
                ["2", "plain", "done"],
            ],
        )
        self.assertEqual((op["row_count"], op["column_count"]), (2, 3))

    def test_op1_unterminated_quote(self):
        op = self.ops[1]
        self.assertFalse(op["ok"])
        self.assertEqual(op["error_code"], "UNTERMINATED_QUOTE")

    def test_op2_char_after_quote(self):
        op = self.ops[2]
        self.assertFalse(op["ok"])
        self.assertEqual(op["error_code"], "CHAR_AFTER_QUOTE")

    def test_op3_column_mismatch(self):
        op = self.ops[3]
        self.assertFalse(op["ok"])
        self.assertEqual(op["error_code"], "COLUMN_MISMATCH")

    def test_op4_bare_cr(self):
        op = self.ops[4]
        self.assertFalse(op["ok"])
        self.assertEqual(op["error_code"], "BARE_CR")

    def test_op5_row_multi_range_header_present(self):
        op = self.ops[5]
        self.assertTrue(op["ok"])
        self.assertEqual(op["kind"], "row")
        self.assertEqual(op["header_mode"], "present")
        self.assertEqual(op["selected_header"], ["id", "item", "amount"])
        self.assertEqual(op["selected_rows"], [1, 2])
        self.assertEqual(op["selected_cols"], [1, 2, 3])
        self.assertEqual(
            op["rows"],
            [["1", "apple", "10"], ["2", "banana", "-42.5"]],
        )
        self.assertIsNone(op["cells"])

    def test_op6_col_reordered_ranges_header_present(self):
        op = self.ops[6]
        self.assertTrue(op["ok"])
        self.assertEqual(op["kind"], "col")
        self.assertEqual(op["header_mode"], "present")
        self.assertEqual(op["selected_header"], ["id", "amount"])
        self.assertEqual(op["selected_rows"], [1, 2])
        self.assertEqual(op["selected_cols"], [1, 3])
        self.assertEqual(op["rows"], [["1", "10"], ["2", "-42.5"]])

    def test_op7_cell_rectangle_header_present(self):
        op = self.ops[7]
        self.assertTrue(op["ok"])
        self.assertEqual(op["kind"], "cell")
        self.assertEqual(op["selected_header"], ["id", "item"])
        self.assertEqual(op["selected_rows"], [1, 2])
        self.assertEqual(op["selected_cols"], [1, 2])
        self.assertEqual(op["rows"], [["1", "apple"], ["2", "banana"]])
        self.assertEqual(op["cells"], [[1, 1], [1, 2], [2, 1], [2, 2]])

    def test_op8_reversed_range_rejected(self):
        op = self.ops[8]
        self.assertFalse(op["ok"])
        self.assertEqual(op["error_code"], "INVALID_FRAGMENT")

    def test_op9_sanitize_defaults_crlf(self):
        op = self.ops[9]
        self.assertTrue(op["ok"])
        self.assertEqual(op["sanitized_count"], 7)
        self.assertEqual(
            op["csv"],
            "'=hdr,val\r\n"
            "'=SUM(A1:A2),'-42.5\r\n"
            "'+cmd,'@at\r\n"
            "'\ttab,\"'\rcr\"\r\n",
        )

    def test_op10_negative_allowed_lf(self):
        op = self.ops[10]
        self.assertTrue(op["ok"])
        self.assertEqual(op["sanitized_count"], 2)
        self.assertEqual(
            op["csv"],
            "k,v\n"
            "n1,-42.5\n"
            "n2,'-1+2\n"
            "n3,'+42.5\n",
        )

    def test_op11_pipeline_cell_star_with_bom(self):
        op = self.ops[11]
        self.assertTrue(op["ok"], op.get("error_code"))
        self.assertTrue(op["bom_stripped"])
        self.assertEqual(op["kind"], "cell")
        self.assertEqual(op["header_mode"], "present")
        self.assertEqual(op["selected_rows"], [1, 2, 3])
        self.assertEqual(op["selected_cols"], [1, 2])
        self.assertEqual(op["row_count"], 3)
        self.assertEqual(op["sanitized_count"], 2)
        self.assertEqual(
            op["csv"],
            "id,val\r\n"
            "1,-42.5\r\n"
            "2,\"'=1,2\"\r\n"
            "3,'-1+3\r\n",
        )


class CliIntegrationTest(unittest.TestCase):
    def test_csv_check_exits_zero_for_both_fixtures(self):
        proc = subprocess.run(
            [sys.executable, "-B", "csv_check.py",
             str(FIXTURES / "basic_csv.json"),
             str(FIXTURES / "strict_rfc4180_7111.json")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_csv", "strict_rfc4180_7111"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_csv_check_no_args_returns_usage_code(self):
        proc = subprocess.run(
            [sys.executable, "-B", "csv_check.py"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Usage", proc.stderr)


class StreamingParserTest(unittest.TestCase):
    def test_plain_crlf_and_lf_records(self):
        result = parse_csv(data="a,b\r\n1,2\nx,y")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rows"], [["a", "b"], ["1", "2"], ["x", "y"]])
        self.assertEqual(result["column_count"], 2)

    def test_quoted_comma_and_doubled_quote(self):
        result = parse_csv(data='a,"x,y""z",b')
        self.assertEqual(result["rows"], [["a", 'x,y"z', "b"]])

    def test_quoted_multiline_preserves_cr_lf(self):
        text = 'a,"line1\r\nline2\nline3",b'
        result = parse_csv(data=text)
        self.assertEqual(result["rows"], [[ "a", "line1\r\nline2\nline3", "b"]])

    def test_bom_stripped_at_stream_start_even_with_empty_chunks(self):
        result = parse_csv(chunks=["", BOM + "a,b\r", "\n1,2"])
        self.assertTrue(result["ok"])
        self.assertTrue(result["bom_stripped"])
        self.assertEqual(result["rows"], [["a", "b"], ["1", "2"]])

    def test_bom_kept_when_disabled(self):
        result = parse_csv(data=BOM + "a,b", strip_bom=False)
        self.assertFalse(result["bom_stripped"])
        self.assertEqual(result["rows"], [[BOM + "a", "b"]])

    def test_internal_bom_never_stripped(self):
        result = parse_csv(data="a" + BOM + "b,c")
        self.assertEqual(result["rows"], [["a" + BOM + "b", "c"]])
        self.assertFalse(result["bom_stripped"])

    def test_split_crlf_across_chunks(self):
        result = parse_csv(chunks=["a,b\r", "\n1,2\r", "\n"])
        self.assertEqual(result["rows"], [["a", "b"], ["1", "2"]])

    def test_split_doubled_quote_across_chunks(self):
        # The escaped pair "" is split exactly at the chunk boundary.
        result = parse_csv(chunks=['a,"x"', '"y",b'])
        self.assertEqual(result["rows"], [["a", 'x"y', "b"]])

    def test_split_multiline_quoted_field_every_boundary(self):
        text = 'id,note\r\n1,"line1\r\nline2""q"\r\n2,ok'
        whole = parse_csv(data=text)
        self.assertTrue(whole["ok"], whole.get("error_code"))
        for cut in range(1, len(text)):
            chunks = [text[:cut], text[cut:]]
            split = parse_csv(chunks=chunks)
            self.assertTrue(split["ok"], (cut, split.get("error_code")))
            self.assertEqual(split["rows"], whole["rows"], cut)

    def test_char_by_char_feeding_matches_whole(self):
        samples = [
            "id,name,score\r\n1,alice,95\r\n2,bob,88\r\n",
            'a,"b,c""d"\r\nx,y\n',
            'z,"multi\r\nline",q\r\nlast,row',
            BOM + "h1,h2\nv1,v2",
        ]
        for text in samples:
            whole = parse_csv(data=text)
            charwise = parse_csv(chunks=[ch for ch in text])
            self.assertEqual(charwise, whole)

    def test_random_chunk_splits_match_whole(self):
        import random
        text = ('a,b,c\r\n1,"x,y""z",3\r\n'
                '2,"line\r\nbreak",c\r\n3,plain,d')
        whole = parse_csv(data=text)
        rng = random.Random(20261205)
        for _ in range(60):
            cuts = sorted({rng.randrange(1, len(text)) for _ in range(rng.randint(1, 8))})
            bounds = [0] + cuts + [len(text)]
            chunks = [text[bounds[i]:bounds[i + 1]] for i in range(len(bounds) - 1)]
            split = parse_csv(chunks=chunks)
            self.assertEqual(split["ok"], whole["ok"])
            self.assertEqual(split["rows"], whole["rows"])
            self.assertEqual(split["error_code"], whole["error_code"])

    def test_unterminated_quote_codes(self):
        self.assertEqual(parse_csv(data='a,"unclosed')["error_code"], "UNTERMINATED_QUOTE")
        self.assertEqual(parse_csv(data='a,"x\r\n')["error_code"], "UNTERMINATED_QUOTE")
        # Two trailing quotes are an escaped literal, still unclosed.
        self.assertEqual(parse_csv(data='a,"abc""')["error_code"], "UNTERMINATED_QUOTE")

    def test_char_after_quote_codes(self):
        self.assertEqual(parse_csv(data='a,"b"x')["error_code"], "CHAR_AFTER_QUOTE")
        self.assertEqual(parse_csv(data='a,"b" c')["error_code"], "CHAR_AFTER_QUOTE")
        self.assertEqual(parse_csv(data='a,"b""c"d')["error_code"], "CHAR_AFTER_QUOTE")

    def test_unexpected_quote_in_unquoted_field(self):
        self.assertEqual(parse_csv(data='a, "b"')["error_code"], "UNEXPECTED_QUOTE")
        self.assertEqual(parse_csv(data='a"b,c')["error_code"], "UNEXPECTED_QUOTE")

    def test_bare_cr_codes(self):
        self.assertEqual(parse_csv(data="a,b\r")["error_code"], "BARE_CR")
        self.assertEqual(parse_csv(data="a,b\rc")["error_code"], "BARE_CR")
        self.assertEqual(parse_csv(chunks=["a,b\r"])["error_code"], "BARE_CR")
        # CR split from a non-LF successor across chunks.
        self.assertEqual(parse_csv(chunks=["a,b\r", "x"])["error_code"], "BARE_CR")

    def test_column_mismatch_strict_and_ragged_lenient(self):
        strict = parse_csv(data="a,b,c\n1,2\n")
        self.assertFalse(strict["ok"])
        self.assertEqual(strict["error_code"], "COLUMN_MISMATCH")
        ragged = parse_csv(data="a,b,c\n1,2\n", strict_columns=False)
        self.assertTrue(ragged["ok"])
        self.assertEqual(ragged["column_count"], 3)
        self.assertEqual(ragged["rows"], [["a", "b", "c"], ["1", "2"]])

    def test_empty_and_blank_records(self):
        empty = parse_csv(data="")
        self.assertEqual((empty["rows"], empty["row_count"], empty["column_count"]),
                         ([], 0, 0))
        bom_only = parse_csv(data=BOM)
        self.assertTrue(bom_only["bom_stripped"])
        self.assertEqual(bom_only["rows"], [])
        self.assertEqual(parse_csv(data="a,b\n")["rows"], [["a", "b"]])
        self.assertEqual(parse_csv(data="a\n\n")["rows"], [["a"], [""]])
        self.assertEqual(parse_csv(data="\n")["rows"], [[""]])

    def test_parser_class_direct_usage(self):
        parser = StreamingCsvParser()
        parser.feed("a,b\r\n")
        parser.feed("1,2\r\n")
        records = parser.finish()
        self.assertEqual(records, [["a", "b"], ["1", "2"]])
        self.assertEqual(parser.column_count, 2)
        self.assertIsNone(parser.error_code)

    def test_non_string_chunk_raises_spec_error(self):
        with self.assertRaises(CsvSpecError):
            StreamingCsvParser().feed(123)
        with self.assertRaises(CsvSpecError):
            parse_csv(chunks=["a,b", 2])
        with self.assertRaises(CsvSpecError):
            parse_csv()
        with self.assertRaises(CsvSpecError):
            parse_csv(data="a", chunks=["b"])


class FragmentGrammarTest(unittest.TestCase):
    DOC = "a1,b1\r\na2,b2\r\na3,b3\r\na4,b4\r\n"

    def test_valid_descriptors(self):
        frag = parse_fragment("row=1")
        self.assertEqual(frag["kind"], "row")
        self.assertEqual(frag["header_mode"], "absent")
        self.assertEqual(frag["ranges"], [(1, 1)])

        frag = parse_fragment("#ROW=1-3;HEADER=PRESENT")
        self.assertEqual(frag["kind"], "row")
        self.assertEqual(frag["header_mode"], "present")
        self.assertEqual(frag["ranges"], [(1, 3)])

        frag = parse_fragment("col=2,1-*")
        self.assertEqual(frag["kind"], "col")
        self.assertEqual(frag["ranges"], [(2, 2), (1, None)])

        frag = parse_fragment("cell=1,1-*,2")
        self.assertEqual(frag["kind"], "cell")
        self.assertEqual(frag["cell_ranges"], [(1, 1, None, 2)])

    def test_invalid_fragments_return_none_and_error_code(self):
        invalid = [
            "", "#", "##row=1",
            "row=0", "row=01", "row=-1", "row=+1",
            "row=4-2", "row=*", "row=*-2", "row=1-", "row=-2",
            "row=1,,2", "row=", "row=1,",
            "col=0", "col=2-1", "col=*",
            "cell=1", "cell=1,", "cell=1,1-0,2", "cell=0,1",
            "cell=1,1-1,0", "cell=", "cell=1,1,,2,2",
            "row =1", "row=1 ", "row= 1", "ROWX=1", "foo=1",
            "row=1;header=yes", "row=1;header=present;header=absent",
            "row=1;foo=bar", "row=1;", ";header=present",
            "row=1;header", "row=1;HEADER=",
        ]
        for fragment in invalid:
            self.assertIsNone(parse_fragment(fragment), fragment)
            result = select_csv(data=self.DOC, fragment=fragment)
            self.assertFalse(result["ok"], fragment)
            self.assertEqual(result["error_code"], "INVALID_FRAGMENT", fragment)
            self.assertEqual(result["cells"], None)

    def test_parse_error_takes_precedence_over_bad_fragment(self):
        result = select_csv(data='a,b\r\n1,"unclosed', fragment="row=9-1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "UNTERMINATED_QUOTE")


class SelectionSemanticsTest(unittest.TestCase):
    ABSENT = "a1,b1\r\na2,b2\r\na3,b3\r\na4,b4\r\n"
    PRESENT = (
        "h1,h2,h3\r\n"
        "r1c1,r1c2,r1c3\r\n"
        "r2c1,r2c2,r2c3\r\n"
        "r3c1,r3c2,r3c3\r\n"
    )

    def test_absent_row_multi_range_merge_sort_dedup(self):
        result = select_csv(data=self.ABSENT, fragment="row=4,1-2,2")
        self.assertTrue(result["ok"])
        self.assertEqual(result["header_mode"], "absent")
        self.assertIsNone(result["selected_header"])
        self.assertEqual(result["selected_rows"], [1, 2, 4])
        self.assertEqual(result["selected_cols"], [1, 2])
        self.assertEqual(result["rows"],
                         [["a1", "b1"], ["a2", "b2"], ["a4", "b4"]])

    def test_absent_row_star_and_oob_clamp(self):
        self.assertEqual(select_csv(data=self.ABSENT, fragment="row=3-*")["selected_rows"],
                         [3, 4])
        oob = select_csv(data=self.ABSENT, fragment="row=9-*")
        self.assertEqual(oob["selected_rows"], [])
        self.assertEqual(oob["rows"], [])
        self.assertEqual(oob["selected_cols"], [1, 2])

    def test_absent_col_merge_star(self):
        result = select_csv(data=self.ABSENT, fragment="col=2,1-*")
        self.assertEqual(result["selected_cols"], [1, 2])
        self.assertEqual(result["selected_rows"], [1, 2, 3, 4])
        self.assertEqual(result["rows"],
                         [["a1", "b1"], ["a2", "b2"], ["a3", "b3"], ["a4", "b4"]])

    def test_col_all_oob_empties_rows(self):
        result = select_csv(data=self.ABSENT, fragment="col=9")
        self.assertTrue(result["ok"])
        self.assertEqual(result["selected_cols"], [])
        self.assertEqual(result["selected_rows"], [])
        self.assertEqual(result["rows"], [])
        self.assertIsNone(result["selected_header"])

    def test_cell_two_points_gap_filled(self):
        result = select_csv(data=self.ABSENT, fragment="cell=1,1,3,2")
        self.assertTrue(result["ok"])
        self.assertEqual(result["kind"], "cell")
        self.assertEqual(result["cells"], [[1, 1], [3, 2]])
        self.assertEqual(result["selected_rows"], [1, 3])
        self.assertEqual(result["selected_cols"], [1, 2])
        # Cartesian grid; (1,2) and (3,1) are union gaps -> "".
        self.assertEqual(result["rows"], [["a1", ""], ["", "b3"]])

    def test_cell_rectangle_and_star_rectangle(self):
        rect = select_csv(data=self.ABSENT, fragment="cell=1,1-2,2")
        self.assertEqual(rect["cells"], [[1, 1], [1, 2], [2, 1], [2, 2]])
        self.assertEqual(rect["rows"], [["a1", "b1"], ["a2", "b2"]])

        star = select_csv(data=self.ABSENT, fragment="cell=2,1-*,2")
        self.assertEqual(star["selected_rows"], [2, 3, 4])
        self.assertEqual(star["selected_cols"], [1, 2])
        self.assertEqual(star["rows"],
                         [["a2", "b2"], ["a3", "b3"], ["a4", "b4"]])

        full_star = select_csv(data=self.PRESENT, fragment="cell=1,1-*,*;header=present")
        self.assertEqual(full_star["selected_rows"], [1, 2, 3])
        self.assertEqual(full_star["selected_cols"], [1, 2, 3])
        self.assertEqual(len(full_star["cells"]), 9)

    def test_cell_all_oob(self):
        result = select_csv(data=self.ABSENT, fragment="cell=9,9")
        self.assertTrue(result["ok"])
        self.assertEqual(result["cells"], [])
        self.assertEqual(result["selected_rows"], [])
        self.assertEqual(result["selected_cols"], [])
        self.assertEqual(result["rows"], [])

    def test_present_row_baseline(self):
        result = select_csv(data=self.PRESENT, fragment="row=1-2;header=present")
        self.assertEqual(result["header_mode"], "present")
        self.assertEqual(result["selected_header"], ["h1", "h2", "h3"])
        self.assertEqual(result["selected_rows"], [1, 2])
        self.assertEqual(result["rows"],
                         [["r1c1", "r1c2", "r1c3"], ["r2c1", "r2c2", "r2c3"]])

    def test_present_col_projection_sorted(self):
        result = select_csv(data=self.PRESENT, fragment="col=3,1;header=present")
        self.assertEqual(result["selected_header"], ["h1", "h3"])
        self.assertEqual(result["selected_cols"], [1, 3])
        self.assertEqual(result["selected_rows"], [1, 2, 3])
        self.assertEqual(result["rows"],
                         [["r1c1", "r1c3"], ["r2c1", "r2c3"], ["r3c1", "r3c3"]])

    def test_present_col_all_oob_header_empty_list(self):
        result = select_csv(data=self.PRESENT, fragment="col=9;header=present")
        self.assertEqual(result["selected_cols"], [])
        self.assertEqual(result["selected_header"], [])
        self.assertEqual(result["selected_rows"], [])
        self.assertEqual(result["rows"], [])

    def test_present_cell_union_gaps_project_header(self):
        result = select_csv(data=self.PRESENT,
                            fragment="cell=1,1,3,3;header=present")
        self.assertEqual(result["cells"], [[1, 1], [3, 3]])
        self.assertEqual(result["selected_header"], ["h1", "h3"])
        self.assertEqual(result["rows"], [["r1c1", ""], ["", "r3c3"]])

    def test_hash_prefix_and_case_keywords(self):
        lower = select_csv(data=self.PRESENT, fragment="#row=1;header=present")
        upper = select_csv(data=self.PRESENT, fragment="#ROW=1;HEADER=PRESENT")
        self.assertEqual(lower["rows"], upper["rows"])
        self.assertEqual(lower["selected_header"], ["h1", "h2", "h3"])


class SanitizeAndExportTest(unittest.TestCase):
    def test_sanitize_trigger_matrix_without_negative_exemption(self):
        for cell in ["=1", "+1", "-1", "@x", "\tx", "\rx"]:
            text, changed = sanitize_cell(cell, allow_negative_numbers=False)
            self.assertTrue(changed, cell)
            self.assertEqual(text, "'" + cell)

    def test_sanitize_negative_exemption_strict_regex(self):
        allowed = ["-42.5", "-0", "-100"]
        for cell in allowed:
            text, changed = sanitize_cell(cell, allow_negative_numbers=True)
            self.assertEqual((text, changed), (cell, False), cell)

        prefixed = ["-1+1", "-=1", "- 42", "--5", "-.5", "+42.5", "=1",
                    "@at", "\ttab", "\rcr"]
        for cell in prefixed:
            text, changed = sanitize_cell(cell, allow_negative_numbers=True)
            self.assertTrue(changed, cell)
            self.assertEqual(text, "'" + cell)

    def test_sanitize_plain_and_empty(self):
        self.assertEqual(sanitize_cell("alice"), ("alice", False))
        self.assertEqual(sanitize_cell(""), ("", False))
        self.assertEqual(sanitize_cell(7), ("7", False))

    def test_export_quotes_special_chars_and_doubles_quotes(self):
        result = export_csv(
            rows=[['a,b', 'he said "hi"', "line1\nline2", "cr\rr"]],
            sanitize=False, crlf=False,
        )
        self.assertEqual(
            result["csv"],
            '"a,b","he said ""hi""","line1\nline2","cr\rr"\n',
        )
        self.assertEqual(result["sanitized_count"], 0)
        self.assertEqual(result["row_count"], 1)

    def test_export_terminators_and_empty_document(self):
        self.assertEqual(export_csv([], sanitize=False)["csv"], "")
        header_only = export_csv([], header=["a", "b"], sanitize=False, crlf=True)
        self.assertEqual(header_only["csv"], "a,b\r\n")
        lf = export_csv([["x"]], sanitize=False, crlf=False)
        self.assertEqual(lf["csv"], "x\n")
        crlf = export_csv([["x"]], sanitize=False, crlf=True)
        self.assertEqual(crlf["csv"], "x\r\n")

    def test_export_sanitizes_header_and_counts(self):
        result = export_csv(
            header=["=h", "ok"],
            rows=[["=1", "-42.5"], ["+x", "plain"]],
            sanitize=True, allow_negative_numbers=False, crlf=False,
        )
        self.assertEqual(result["sanitized_count"], 4)
        self.assertEqual(result["csv"],
                         "'=h,ok\n'=1,'-42.5\n'+x,plain\n")

    def test_export_negative_switch(self):
        result = export_csv(
            rows=[["-42.5"], ["-1+2"], ["+1"]],
            sanitize=True, allow_negative_numbers=True, crlf=False,
        )
        self.assertEqual(result["sanitized_count"], 2)
        self.assertEqual(result["csv"], "-42.5\n'-1+2\n'+1\n")

    def test_export_schema_errors(self):
        with self.assertRaises(CsvSpecError):
            export_csv([["a", "b"], ["c"]])
        with self.assertRaises(CsvSpecError):
            export_csv([["a"]], header=["a", "b"])
        with self.assertRaises(CsvSpecError):
            export_csv([["a"]], header=[])
        with self.assertRaises(CsvSpecError):
            export_csv("not-a-list")


class PipelineAndCaseSchemaTest(unittest.TestCase):
    def test_pipeline_propagates_bom_and_header_baseline(self):
        result = run_pipeline(
            chunks=[BOM + "h1,h2\r\n", "v1,v2\r\n"],
            fragment="row=1;header=present",
            sanitize=False, crlf=True,
        )
        self.assertTrue(result["ok"], result.get("error_code"))
        self.assertTrue(result["bom_stripped"])
        self.assertEqual(result["kind"], "row")
        self.assertEqual(result["header_mode"], "present")
        self.assertEqual(result["csv"], "h1,h2\r\nv1,v2\r\n")
        self.assertEqual(result["row_count"], 1)

    def test_pipeline_parse_failure_shape(self):
        result = run_pipeline(data='a,b\r\n1,"x\r\n', fragment="row=1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "UNTERMINATED_QUOTE")
        self.assertIsNone(result["csv"])
        self.assertEqual(result["row_count"], 0)
        self.assertEqual(result["sanitized_count"], 0)

    def test_pipeline_invalid_fragment_shape(self):
        result = run_pipeline(data="a,b\n1,2\n", fragment="row=9-1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INVALID_FRAGMENT")
        self.assertIsNone(result["csv"])

    def test_case_schema_failures_are_case_level(self):
        bad_cases = [
            ["not", "a", "dict"],
            {"operations": "nope"},
            {"operations": [{"op": "frobnicate"}]},
            {"operations": [{"op": "parse"}]},  # no data/chunks
            {"operations": [{"op": "parse", "data": "a", "chunks": ["b"]}]},
            {"operations": [{"op": "parse", "chunks": ["a", 2]}]},
            {"operations": [{"op": "parse", "chunks": "abc"}]},
            {"operations": [{"op": "parse", "data": "a,b\n", "header": "true"}]},
            {"operations": [{"op": "export", "rows": [["a", "b"], ["c"]]}]},
            {"operations": [{"op": "export", "header": [], "rows": [["a"]]}]},
            {"operations": [{"op": "export", "header": "k", "rows": []}]},
            {"operations": ["not-an-object"]},
            {"operations": [{"op": "export", "rows": [], "crlf": 1}]},
            {"operations": [{"op": "select", "fragment": 7}]},
        ]
        for case in bad_cases:
            report = evaluate_case(case)
            self.assertFalse(report["valid"], case)
            self.assertIsNotNone(report["error"])
            self.assertEqual(report["results"], [])

    def test_runtime_op_failures_keep_case_valid(self):
        report = evaluate_case(STRICT_CASE)
        self.assertTrue(report["valid"])
        codes = [op.get("error_code") for op in report["results"]]
        self.assertIn("UNTERMINATED_QUOTE", codes)
        self.assertIn("INVALID_FRAGMENT", codes)


if __name__ == "__main__":
    unittest.main()
