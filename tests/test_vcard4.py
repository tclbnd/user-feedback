"""Unit tests for the RFC 6350 / RFC 6868 vCard 4.0 engine."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Allow direct execution (``python3 tests/test_vcard4.py``) as well as
# ``python3 -m unittest discover`` from the project root.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vcard4 import canonicalize_vcards, parse_vcards, run_operations  # noqa: E402
from vcard4 import vcard as vc  # noqa: E402
import vcard4_check  # noqa: E402

FIXTURES = ROOT / "fixtures"

STRICT_TEXT = (
    "BEGIN:VCARD\r\n"
    "VERSION:4.0\r\n"
    "FN;PREF=2:Secondary Name\r\n"
    "FN;PREF=1:Primary\r\n  Name\r\n"
    'Item1.ADR;TYPE=work,home;LABEL="Room 1: A, B; ^\'VIP^\'^nFloor 2":'
    ";;123 Main\\;St\\,Apt 4;City;;;\r\n"
    "N:Doe\\,Sr.;John,Jon;;;Jr.\r\n"
    "CATEGORIES:ai\\,ml,backend\r\n"
    "END:VCARD\r\n"
)

LONG_FN = "张伟是一位专注于分布式系统与人工智能基础架构研发的高级工程师兼技术负责人"

CHINESE_CANON_TEXT = (
    "BEGIN:VCARD\r\n"
    "VERSION:4.0\r\n"
    f"FN:{LONG_FN}\r\n"
    "EMAIL;PREF=2:b@example.com\r\n"
    "EMAIL;PREF=1;TYPE=work;TYPE=internet:a@example.com\r\n"
    "END:VCARD\r\n"
)


def card_text(body, version="4.0"):
    """Wrap property lines (already containing CRLF or plain lines)."""
    if isinstance(body, str):
        body = [body]
    lines = ["BEGIN:VCARD", f"VERSION:{version}"]
    lines.extend(body)
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def one_prop(body, name, version="4.0"):
    """Parse a card that always carries a valid FN and return ``name`` prop."""
    if isinstance(body, str):
        body = [body]
    text = card_text(["FN:Fixture"] + body, version=version)
    res = parse_vcards(text)
    assert res["ok"], res
    return next(p for p in res["cards"][0]["properties"] if p["name"] == name)


def property_signature(card):
    """Order-independent JSON signature of a card's property models."""
    return sorted(
        json.dumps(p, sort_keys=True, ensure_ascii=False)
        for p in card["properties"]
    )


class TestVCard4Basic(unittest.TestCase):
    def test_parse_simple_card(self):
        text = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Alice\r\nEND:VCARD\r\n"
        res = parse_vcards(text)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["cards"]), 1)
        self.assertEqual(res["cards"][0]["version"], "4.0")
        self.assertEqual(res["cards"][0]["fn"], "Alice")
        names = [p["name"] for p in res["cards"][0]["properties"]]
        self.assertEqual(names, ["FN"])  # VERSION is not a property

    def test_canonicalize_simple(self):
        text = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Bob\r\nEND:VCARD\r\n"
        res = canonicalize_vcards(text)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["card_count"], 1)
        self.assertEqual(
            res["text"],
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Bob\r\nEND:VCARD\r\n",
        )

    def test_run_operations_passthrough(self):
        ops = [
            {"op": "parse", "text": card_text("FN:Ops")},
            {"op": "canonicalize", "text": card_text("FN:Ops")},
        ]
        out = run_operations(ops)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["op"], "parse")
        self.assertEqual(out[1]["op"], "canonicalize")
        with self.assertRaises(ValueError):
            run_operations([{"op": "bogus", "text": "x"}])


class TestUnfolding(unittest.TestCase):
    def test_crlf_fold_keeps_extra_space(self):
        res = parse_vcards(STRICT_TEXT)
        self.assertTrue(res["ok"], res)
        fn_values = [p["value"] for p in res["cards"][0]["properties"] if p["name"] == "FN"]
        self.assertIn("Primary Name", fn_values)  # newline + first of 2 spaces stripped

    def test_lf_tab_fold_consumes_only_tab(self):
        text = "BEGIN:VCARD\nVERSION:4.0\nFN:Hello\n\tWorld\nEND:VCARD\n"
        res = parse_vcards(text)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["cards"][0]["fn"], "HelloWorld")

    def test_unfold_helper_rules(self):
        lines = vc.unfold_lines("A\r\n B\r\n  C\n\tD")
        self.assertEqual(lines, ["AB CD"])
        self.assertEqual(vc.unfold_lines("A\r\nB"), ["A", "B"])
        self.assertEqual(vc.unfold_lines(""), [""])

    def test_fold_marker_inside_long_value_is_round_trip_safe(self):
        # A continuation that itself carries extra whitespace after the marker
        # must survive unfold exactly.
        text = card_text("FN:X\r\n  Y")  # CRLF + two spaces -> one space kept
        res = parse_vcards(text)
        self.assertEqual(res["cards"][0]["fn"], "X Y")

    def test_lf_only_line_endings_equivalent_to_crlf(self):
        lf_text = STRICT_TEXT.replace("\r\n", "\n")
        crlf = parse_vcards(STRICT_TEXT)
        lf = parse_vcards(lf_text)
        self.assertTrue(crlf["ok"], crlf)
        self.assertTrue(lf["ok"], lf)
        self.assertEqual(
            property_signature(crlf["cards"][0]),
            property_signature(lf["cards"][0]),
        )


class TestParameterLexingAndRfc6868(unittest.TestCase):
    def test_quoted_param_protects_colon_semicolon_comma(self):
        res = parse_vcards(STRICT_TEXT)
        self.assertTrue(res["ok"], res)
        adr = next(p for p in res["cards"][0]["properties"] if p["name"] == "ADR")
        self.assertEqual(adr["group"], "item1")
        self.assertEqual(adr["params"]["TYPE"], ["work", "home"])
        self.assertEqual(
            adr["params"]["LABEL"],
            ['Room 1: A, B; "VIP"\nFloor 2'],
        )

    def test_rfc6868_decode_sequences(self):
        self.assertEqual(vc.rfc6868_decode("^n"), "\n")
        self.assertEqual(vc.rfc6868_decode("^^"), "^")
        self.assertEqual(vc.rfc6868_decode("^'"), '"')
        # Unknown escape stays literal.
        self.assertEqual(vc.rfc6868_decode("^x"), "^x")
        self.assertEqual(vc.rfc6868_decode("a^b^c"), "a^b^c")
        # Encode/decode round trip over tricky characters.
        for raw in ['Room 1: A, B; "VIP"\nFloor 2', "a^b", 'say "hi"', "line1\nline2"]:
            self.assertEqual(vc.rfc6868_decode(vc.rfc6868_encode(raw)), raw)

    def test_unquoted_comma_list_and_duplicate_merge(self):
        text = card_text([
            "FN:Merge",
            "EMAIL;TYPE=work;TYPE=internet;X-FOO=bar,baz:e@example.com",
        ])
        res = parse_vcards(text)
        self.assertTrue(res["ok"], res)
        email = next(p for p in res["cards"][0]["properties"] if p["name"] == "EMAIL")
        self.assertEqual(email["params"]["TYPE"], ["work", "internet"])
        self.assertEqual(email["params"]["X-FOO"], ["bar", "baz"])
        self.assertEqual(email["group"], None)

    def test_group_lower_and_names_upper(self):
        res = parse_vcards(STRICT_TEXT)
        adr = next(p for p in res["cards"][0]["properties"] if p["name"] == "ADR")
        self.assertEqual(adr["group"], "item1")
        text = card_text(["FN:G", "mygroup.x-foo;PREF=1:v"])
        prop = parse_vcards(text)["cards"][0]["properties"][1]
        self.assertEqual(prop["group"], "mygroup")
        self.assertEqual(prop["name"], "X-FOO")
        self.assertEqual(prop["params"]["PREF"], ["1"])

    def test_quoted_values_are_single_items(self):
        text = card_text(["FN:Q", 'NOTE;P="a,b;c:d;^\'q^\'":body'])
        res = parse_vcards(text)
        self.assertTrue(res["ok"], res)
        note = next(p for p in res["cards"][0]["properties"] if p["name"] == "NOTE")
        self.assertEqual(note["params"]["P"], ['a,b;c:d;"q"'])

    def test_unterminated_quote_is_error(self):
        res = parse_vcards(card_text('NOTE;P="oops:body'))
        self.assertFalse(res["ok"])
        self.assertIn(res["error_code"], {"MALFORMED_PARAM", "MALFORMED_LINE"})

    def test_delimiter_parameter_canonical_quoting_round_trip(self):
        text = card_text(["FN:Q", 'X-CUSTOM;P="a:b;c,d":v'])
        can = canonicalize_vcards(text)
        self.assertTrue(can["ok"], can)
        self.assertIn('X-CUSTOM;P="a:b;c,d":v', can["text"])
        again = parse_vcards(can["text"])
        self.assertTrue(again["ok"], again)
        prop = next(
            p for p in again["cards"][0]["properties"] if p["name"] == "X-CUSTOM"
        )
        self.assertEqual(prop["params"]["P"], ["a:b;c,d"])


class TestValidation(unittest.TestCase):
    def test_unsupported_version_30(self):
        res = parse_vcards(card_text("FN:X", version="3.0"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UNSUPPORTED_VERSION")
        self.assertEqual(res["cards"], [])
        can = canonicalize_vcards(card_text("FN:X", version="3.0"))
        self.assertFalse(can["ok"])
        self.assertEqual(can["error_code"], "UNSUPPORTED_VERSION")
        self.assertIsNone(can["text"])
        self.assertEqual(can["card_count"], 0)

    def test_version_without_patch_is_unsupported(self):
        res = parse_vcards("BEGIN:VCARD\r\nVERSION:4\r\nFN:X\r\nEND:VCARD\r\n")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UNSUPPORTED_VERSION")

    def test_canonicalize_error_result_shape(self):
        cases = [
            ("BEGIN:VCARD\r\nVERSION:4.0\r\nEND:VCARD\r\n", "MISSING_FN"),
            (card_text("FN;PREF=999:X"), "INVALID_PREF"),
            (card_text("FN:X", version="2.1"), "UNSUPPORTED_VERSION"),
        ]
        for text, code in cases:
            can = canonicalize_vcards(text)
            self.assertEqual(can["op"], "canonicalize")
            self.assertFalse(can["ok"], text)
            self.assertEqual(can["error_code"], code)
            self.assertIsNone(can["text"])
            self.assertEqual(can["card_count"], 0)

    def test_missing_version_fails(self):
        text = "BEGIN:VCARD\r\nFN:X\r\nEND:VCARD\r\n"
        res = parse_vcards(text)
        self.assertFalse(res["ok"])

    def test_duplicate_version_fails(self):
        text = (
            "BEGIN:VCARD\r\nVERSION:4.0\r\nVERSION:4.0\r\nFN:X\r\nEND:VCARD\r\n"
        )
        self.assertFalse(parse_vcards(text)["ok"])

    def test_missing_fn(self):
        res = parse_vcards("BEGIN:VCARD\r\nVERSION:4.0\r\nEMAIL:a@x\r\nEND:VCARD\r\n")
        self.assertEqual(res["error_code"], "MISSING_FN")

    def test_empty_fn(self):
        res = parse_vcards(card_text("FN:"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "MISSING_FN")

    def test_invalid_pref_codes(self):
        for bad in ("0", "101", "abc", "1.5", ""):
            res = parse_vcards(card_text(f"FN;PREF={bad}:X"))
            self.assertFalse(res["ok"], f"PREF={bad!r} should fail")
            self.assertEqual(res["error_code"], "INVALID_PREF", bad)

    def test_pref_list_and_duplicate_invalid(self):
        self.assertEqual(
            parse_vcards(card_text("FN;PREF=1,2:X"))["error_code"], "INVALID_PREF"
        )
        self.assertEqual(
            parse_vcards(card_text("FN;PREF=1;PREF=2:X"))["error_code"],
            "INVALID_PREF",
        )

    def test_pref_boundaries_valid(self):
        for good in ("1", "100"):
            res = parse_vcards(card_text(f"FN;PREF={good}:X"))
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["cards"][0]["properties"][0]["pref"], int(good))

    def test_fn_pref_selection(self):
        text = card_text([
            "FN;PREF=2:Secondary",
            "FN;PREF=1:Primary",
            "FN:NoPref",
        ])
        card = parse_vcards(text)["cards"][0]
        self.assertEqual(card["fn"], "Primary")

    def test_fn_tie_keeps_first_occurrence(self):
        text = card_text(["FN;PREF=1:First", "FN;PREF=1:Second"])
        self.assertEqual(parse_vcards(text)["cards"][0]["fn"], "First")

    def test_fn_without_pref_keeps_first(self):
        text = card_text(["FN:First", "FN:Second"])
        self.assertEqual(parse_vcards(text)["cards"][0]["fn"], "First")


class TestStructuredAndListValues(unittest.TestCase):
    def test_strict_n_structure(self):
        card = parse_vcards(STRICT_TEXT)["cards"][0]
        n = next(p for p in card["properties"] if p["name"] == "N")
        self.assertEqual(n["value"], [
            ["Doe,Sr."],
            ["John", "Jon"],
            [""],
            [""],
            ["Jr."],
        ])

    def test_strict_adr_structure(self):
        card = parse_vcards(STRICT_TEXT)["cards"][0]
        adr = next(p for p in card["properties"] if p["name"] == "ADR")
        self.assertEqual(adr["value"], [
            [""],
            [""],
            ["123 Main;St,Apt 4"],
            ["City"],
            [""],
            [""],
            [""],
        ])

    def test_n_short_padding(self):
        prop = one_prop("N:Doe", "N")
        self.assertEqual(prop["value"], [["Doe"], [], [], [], []])

    def test_adr_short_padding(self):
        prop = one_prop("ADR:Street;City", "ADR")
        self.assertEqual(prop["value"], [["Street"], ["City"], [], [], [], [], []])

    def test_escaped_separators_in_structured(self):
        prop = one_prop(r"N:Doe\,Jr.;John\;Jon", "N")
        self.assertEqual(prop["value"], [
            ["Doe,Jr."],
            ["John;Jon"],
            [],
            [],
            [],
        ])

    def test_categories_split_and_unescape(self):
        prop = one_prop(r"CATEGORIES:ai\,ml,backend", "CATEGORIES")
        self.assertEqual(prop["value"], ["ai,ml", "backend"])

    def test_nickname_list(self):
        prop = one_prop(r"NICKNAME:Johnny\,Boy,Jo", "NICKNAME")
        self.assertEqual(prop["value"], ["Johnny,Boy", "Jo"])

    def test_scalar_unescape_all_sequences(self):
        prop = one_prop(r"NOTE:line1\nline2\,comma\;semi\\back", "NOTE")
        self.assertEqual(prop["value"], "line1\nline2,comma;semi\\back")

    def test_canonical_value_escaping_round_trips(self):
        text = card_text([
            "FN:Round",
            r"NOTE:a\;b\,c\\d\nnewline",
            r"CATEGORIES:x\,y,z",
            r"N:Doe\,Sr.;John,Jon;;;Jr.",
            r"ADR:;;123 Main\;St\,Apt 4;City;;;",
        ])
        c1 = canonicalize_vcards(text)
        self.assertTrue(c1["ok"], c1)
        c2 = canonicalize_vcards(c1["text"])
        self.assertTrue(c2["ok"], c2)
        self.assertEqual(c2["text"], c1["text"])  # idempotent
        reparsed = parse_vcards(c1["text"])
        self.assertTrue(reparsed["ok"])
        # Full property models (params + decoded values) survive the round trip
        # as a multiset, independent of the normalized output ordering.
        orig = parse_vcards(text)["cards"][0]
        again = reparsed["cards"][0]
        self.assertEqual(property_signature(orig), property_signature(again))


class TestMultiCardAndStructure(unittest.TestCase):
    def test_two_cards_with_blank_lines(self):
        text = (
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Alice\r\nEND:VCARD\r\n\r\n"
            "\r\n"
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Bob\r\nEND:VCARD\r\n\r\n"
        )
        res = parse_vcards(text)
        self.assertTrue(res["ok"], res)
        self.assertEqual([c["fn"] for c in res["cards"]], ["Alice", "Bob"])

    def test_multicard_canonical_count(self):
        text = (
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:A\r\nEND:VCARD\r\n"
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:B\r\nEND:VCARD\r\n"
        )
        can = canonicalize_vcards(text)
        self.assertTrue(can["ok"])
        self.assertEqual(can["card_count"], 2)
        self.assertEqual(can["text"].count("BEGIN:VCARD"), 2)
        self.assertEqual(can["text"].count("END:VCARD"), 2)

    def test_second_invalid_card_fails_operation(self):
        text = (
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Good\r\nEND:VCARD\r\n"
            "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Bad\r\nEND:VCARD\r\n"
        )
        res = parse_vcards(text)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UNSUPPORTED_VERSION")

    def test_unclosed_card(self):
        res = parse_vcards("BEGIN:VCARD\r\nVERSION:4.0\r\nFN:X\r\n")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UNCLOSED_CARD")

    def test_nested_begin(self):
        text = (
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Outer\r\n"
            "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Inner\r\nEND:VCARD\r\n"
            "END:VCARD\r\n"
        )
        res = parse_vcards(text)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "NESTED_CARD")

    def test_content_outside_cards(self):
        res = parse_vcards("GARBAGE:value\r\nBEGIN:VCARD\r\nVERSION:4.0\r\nFN:X\r\nEND:VCARD\r\n")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UNEXPECTED_CONTENT")

    def test_colonless_line_outside_cards_is_malformed(self):
        res = parse_vcards("GARBAGE LINE\r\nBEGIN:VCARD\r\nVERSION:4.0\r\nFN:X\r\nEND:VCARD\r\n")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "MALFORMED_LINE")

    def test_empty_text(self):
        self.assertFalse(parse_vcards("")["ok"])
        self.assertFalse(parse_vcards("   \r\n\t\r\n")["ok"])


class TestCanonicalOrderingAndFolding(unittest.TestCase):
    def test_basic_fixture_canonical_order(self):
        payload = json.loads((FIXTURES / "basic_vcard4.json").read_text(encoding="utf-8"))
        can = canonicalize_vcards(payload["operations"][1]["text"])
        self.assertTrue(can["ok"], can)
        self.assertEqual(
            can["text"],
            "BEGIN:VCARD\r\nVERSION:4.0\r\n"
            "EMAIL;TYPE=work:alice@example.com\r\n"
            "FN:Alice Smith\r\nEND:VCARD\r\n",
        )

    def test_chinese_long_fn_folds_at_75_bytes(self):
        can = canonicalize_vcards(CHINESE_CANON_TEXT)
        self.assertTrue(can["ok"], can)
        physical = can["text"].split("\r\n")
        # The text ends with CRLF, so split leaves a trailing empty item.
        self.assertEqual(physical[-1], "")
        lines = physical[:-1]
        for line in lines:
            self.assertLessEqual(len(line.encode("utf-8")), 75, line)
        # Locate the folded FN group and verify exact character boundaries.
        fn_idx = next(i for i, ln in enumerate(lines) if ln.startswith("FN:"))
        fn_group = [lines[fn_idx]]
        j = fn_idx + 1
        while j < len(lines) and lines[j].startswith(" "):
            fn_group.append(lines[j])
            j += 1
        self.assertEqual(fn_group[0], "FN:" + LONG_FN[:24])
        self.assertEqual(len(fn_group[0].encode("utf-8")), 75)
        self.assertEqual(fn_group[1], " " + LONG_FN[24:])
        self.assertLessEqual(len(fn_group[1].encode("utf-8")), 75)
        # Folded continuation begins with exactly one space.
        for ln in fn_group[1:]:
            self.assertFalse(ln.startswith("  "))
        # Reconstruct the logical line from the physical fold group.
        reconstructed = fn_group[0] + "".join(ln[1:] for ln in fn_group[1:])
        self.assertEqual(reconstructed, "FN:" + LONG_FN)
        # Round trip: unfolding the canonical text reproduces the input model.
        reparsed = parse_vcards(can["text"])
        self.assertTrue(reparsed["ok"], reparsed)
        card = reparsed["cards"][0]
        self.assertEqual(card["fn"], LONG_FN)
        # Idempotent.
        self.assertEqual(canonicalize_vcards(can["text"])["text"], can["text"])

    def test_email_pref_sort_and_param_name_sort(self):
        can = canonicalize_vcards(CHINESE_CANON_TEXT)
        text = can["text"]
        email_lines = [ln for ln in text.split("\r\n") if ln.startswith("EMAIL")]
        self.assertEqual(email_lines[0], "EMAIL;PREF=1;TYPE=work,internet:a@example.com")
        self.assertEqual(email_lines[1], "EMAIL;PREF=2:b@example.com")
        # PREF rank ordering beats original occurrence order.
        self.assertLess(text.index("PREF=1"), text.index("PREF=2"))

    def test_strict_text_canonical_normalization(self):
        can = canonicalize_vcards(STRICT_TEXT)
        self.assertTrue(can["ok"], can)
        text = can["text"]
        # FN reordered by PREF (1 before 2) at the logical-line level.
        logical = vc.unfold_lines(text)
        fn_logical = [ln for ln in logical if ln.startswith("FN;")]
        self.assertEqual(fn_logical[0], "FN;PREF=1:Primary Name")
        self.assertEqual(fn_logical[1], "FN;PREF=2:Secondary Name")
        # Parameters sorted by name: LABEL before TYPE; RFC 6868 form and
        # escaped ADR value survive (the long ADR line may be folded, so
        # inspect unfolded logical lines).
        adr_logical = next(ln for ln in logical if ln.startswith("item1.ADR"))
        self.assertEqual(
            adr_logical,
            'item1.ADR;LABEL="Room 1: A, B; ^\'VIP^\'^nFloor 2";TYPE=work,home:'
            ";;123 Main\\;St\\,Apt 4;City;;;",
        )
        # Every physical line stays within the byte budget.
        for physical in text.split("\r\n")[:-1]:
            self.assertLessEqual(len(physical.encode("utf-8")), 75)
        # Canonical output re-parses to the same semantic model as a multiset
        # and is stable under a second canonicalization.
        reparsed = parse_vcards(text)
        self.assertTrue(reparsed["ok"], reparsed)
        self.assertEqual(canonicalize_vcards(text)["text"], text)
        orig = parse_vcards(STRICT_TEXT)["cards"][0]
        again = reparsed["cards"][0]
        self.assertEqual(orig["fn"], again["fn"])
        self.assertEqual(property_signature(orig), property_signature(again))

    def test_fold_ascii_widths(self):
        folded = vc.fold_content_line("FN:" + "A" * 100)
        self.assertEqual(len(folded[0].encode("utf-8")), 75)
        self.assertEqual(len(folded[1].encode("utf-8")), 29)  # 1 space + 28 A
        reconstructed = "".join(ln[1:] if ln.startswith(" ") else ln for ln in folded)
        self.assertEqual(reconstructed, "FN:" + "A" * 100)

    def test_fold_never_splits_multibyte(self):
        line = "FN:" + "张" * 25  # 3 + 75 = 78 bytes
        folded = vc.fold_content_line(line)
        self.assertEqual(len(folded), 2)
        self.assertEqual(len(folded[0].encode("utf-8")), 75)
        self.assertEqual(len(folded[1].encode("utf-8")), 4)  # space + one 3-byte char
        for physical in folded:
            physical.encode("utf-8").decode("utf-8")  # valid by construction
        reconstructed = "".join(ln[1:] if ln.startswith(" ") else ln for ln in folded)
        self.assertEqual(reconstructed, line)

    def test_short_line_not_folded(self):
        self.assertEqual(vc.fold_content_line("FN:短"), ["FN:短"])

    def test_multi_card_long_values_all_lines_budgeted_and_round_trip(self):
        long_note = "N" * 200
        text = (
            card_text(["FN:One", f"NOTE:{long_note}"])
            + card_text(["FN:Two", "EMAIL:y@example.com"])
        )
        can = canonicalize_vcards(text)
        self.assertTrue(can["ok"], can)
        self.assertEqual(can["card_count"], 2)
        physical = can["text"].split("\r\n")[:-1]
        for line in physical:
            self.assertLessEqual(len(line.encode("utf-8")), 75, line)
        reparsed = parse_vcards(can["text"])
        self.assertTrue(reparsed["ok"], reparsed)
        self.assertEqual([c["fn"] for c in reparsed["cards"]], ["One", "Two"])
        note = next(
            p for p in reparsed["cards"][0]["properties"] if p["name"] == "NOTE"
        )
        self.assertEqual(note["value"], long_note)
        self.assertEqual(canonicalize_vcards(can["text"])["text"], can["text"])


class TestFixturesAndCli(unittest.TestCase):
    def test_both_fixtures_operations_succeed(self):
        for name in ("basic_vcard4.json", "strict_vcard4.json"):
            payload = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
            results = run_operations(payload["operations"])
            self.assertEqual(len(results), len(payload["operations"]), name)
            for result in results:
                self.assertTrue(result["ok"], (name, result))

        strict = json.loads((FIXTURES / "strict_vcard4.json").read_text(encoding="utf-8"))
        parse_res = run_operations([strict["operations"][0]])[0]
        card = parse_res["cards"][0]
        self.assertEqual(card["fn"], "Primary Name")
        can_res = run_operations([strict["operations"][1]])[0]
        self.assertTrue(can_res["ok"])
        self.assertIn("\r\n 的高级工程师兼技术负责人\r\n", can_res["text"])

    def test_cli_no_args_returns_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = vcard4_check.main([])
        self.assertEqual(code, 2)
        self.assertIn("usage", err.getvalue())

    def test_cli_fixtures_exit_zero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = vcard4_check.main([
                str(FIXTURES / "basic_vcard4.json"),
                str(FIXTURES / "strict_vcard4.json"),
            ])
        self.assertEqual(code, 0)
        reports = json.loads(out.getvalue())
        self.assertEqual([r["name"] for r in reports], ["basic_vcard4", "strict_vcard4"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_cli_invalid_schema_exit_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"name": "bad", "operations": []}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = vcard4_check.main([str(bad)])
            self.assertEqual(code, 1)
            reports = json.loads(out.getvalue())
            self.assertEqual(len(reports), 1)
            self.assertFalse(reports[0]["valid"])
            self.assertEqual(reports[0]["results"], [])
            self.assertIsNotNone(reports[0]["error"])

    def test_cli_unreadable_file_reported(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = vcard4_check.main([str(FIXTURES / "does_not_exist.json")])
        self.assertEqual(code, 1)
        reports = json.loads(out.getvalue())
        self.assertFalse(reports[0]["valid"])
        self.assertIsNotNone(reports[0]["error"])

    def test_cli_subprocess_on_fixtures(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "vcard4_check.py"),
             str(FIXTURES / "basic_vcard4.json"), str(FIXTURES / "strict_vcard4.json")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(r["valid"] for r in reports))

    def test_cli_subprocess_no_args_exits_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "vcard4_check.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)

