import contextlib
import hashlib
import io
import json
import math
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cbor_verify
from cboragent import CborError, encode_deterministic, evaluate_case, verify_cbor

FIXTURES = ROOT / "fixtures"


def hx(text):
    return bytes.fromhex(text)


def codes(report):
    return [v["code"] for v in report["violations"]]


def code_set(report):
    return set(codes(report))


def f16(value):
    return "f9" + struct.pack(">e", value).hex()


def f32(value):
    return "fa" + struct.pack(">f", value).hex()


def f64(value):
    return "fb" + struct.pack(">d", value).hex()


class TestFixtures(unittest.TestCase):
    def test_basic_state_fixture(self):
        case = json.loads((FIXTURES / "basic_state.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)
        self.assertTrue(rep["well_formed"])
        self.assertTrue(rep["deterministic"])
        self.assertEqual(rep["violations"], [])
        self.assertEqual(rep["canonical_hex"], case["cbor_hex"])
        self.assertEqual(
            rep["canonical_sha256"],
            hashlib.sha256(bytes.fromhex(case["cbor_hex"])).hexdigest(),
        )
        self.assertEqual(rep["summary"], {
            "root_type": "map", "item_count": 5, "max_depth": 2, "tags": [],
        })

    def test_non_deterministic_fixture_detects_every_defect(self):
        case = json.loads((FIXTURES / "non_deterministic.json").read_text(encoding="utf-8"))
        rep = evaluate_case(case)

        # The packed replay fixture is syntactically valid CBOR: all its
        # problems are Core Deterministic Encoding violations.
        self.assertTrue(rep["well_formed"])
        self.assertFalse(rep["deterministic"])
        self.assertIsNone(rep["error"])
        self.assertEqual(rep["name"], "non_deterministic")
        self.assertEqual(rep["input_bytes"], 51)

        found = code_set(rep)
        for code in (
            "NON_MINIMAL_ARG",
            "INDEFINITE_LENGTH",
            "NON_MINIMAL_FLOAT",
            "NON_CANONICAL_NAN",
            "UNSORTED_MAP_KEYS",
        ):
            self.assertIn(code, found, f"expected violation {code}, got {codes(rep)}")

        # One non-minimal integer argument (18 05 for uint 5).
        self.assertEqual(codes(rep).count("NON_MINIMAL_ARG"), 1)
        # Root indefinite map (bf) and indefinite text key (7f).
        self.assertEqual(codes(rep).count("INDEFINITE_LENGTH"), 2)
        # 1.5 and -0.0 ride binary64 but shrink losslessly to binary16;
        # the NaN is reported under its dedicated canonical-NaN code.
        self.assertEqual(codes(rep).count("NON_MINIMAL_FLOAT"), 2)
        self.assertEqual(codes(rep).count("NON_CANONICAL_NAN"), 1)
        self.assertEqual(codes(rep).count("UNSORTED_MAP_KEYS"), 1)

        expected_canon = (
            "a3"            # definite map of 3 pairs, bytewise key order
            "1864"          # key 100 (canonical)  -- sorts first (0x18 ...)
            "83" + f16(1.5) + f16(-0.0) + "f97e00"  # [1.5, -0.0, NaN] as f16
            "2005"          # key -1, value 5
            "626169"        # key "ai" (indefinite chunks collapsed)
            "c1fb41d452d9ec200000"  # tag 1 + f64 that cannot shrink losslessly
        )
        self.assertEqual(rep["canonical_hex"], expected_canon)
        self.assertEqual(rep["canonical_bytes"], 28)
        self.assertEqual(
            rep["canonical_sha256"],
            hashlib.sha256(bytes.fromhex(expected_canon)).hexdigest(),
        )
        self.assertEqual(rep["summary"]["root_type"], "map")
        self.assertEqual(rep["summary"]["tags"], [1])
        self.assertEqual(rep["summary"]["item_count"], 13)
        self.assertEqual(rep["summary"]["max_depth"], 3)

        # The canonical snapshot is itself fully deterministic and stable.
        again = verify_cbor(hx(expected_canon))
        self.assertTrue(again["well_formed"])
        self.assertTrue(again["deterministic"])
        self.assertEqual(again["violations"], [])
        self.assertEqual(again["canonical_hex"], expected_canon)

    def test_cli_reports_fixture_and_exits_one(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = cbor_verify.main([str(FIXTURES / "non_deterministic.json")])
        self.assertEqual(rc, 1)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["name"], "non_deterministic")
        self.assertFalse(reports[0]["deterministic"])
        self.assertIn("UNSORTED_MAP_KEYS", code_set(reports[0]))

    def test_cli_basic_fixture_exits_zero(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = cbor_verify.main([str(FIXTURES / "basic_state.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertTrue(reports[0]["deterministic"])

    def test_cli_no_args_exits_two(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = cbor_verify.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Usage", stderr.getvalue())


class TestMinimalArguments(unittest.TestCase):
    def assertDeterministicHex(self, cbor_hex, canonical=None):
        rep = verify_cbor(hx(cbor_hex))
        self.assertTrue(rep["well_formed"], rep)
        self.assertTrue(rep["deterministic"], rep["violations"])
        self.assertEqual(rep["violations"], [])
        if canonical is not None:
            self.assertEqual(rep["canonical_hex"], canonical)

    def test_shortest_integer_encodings_accepted(self):
        self.assertDeterministicHex("00", "00")          # uint 0 direct
        self.assertDeterministicHex("17", "17")          # uint 23 direct
        self.assertDeterministicHex("1818", "1818")      # uint 24 needs ai=24
        self.assertDeterministicHex("18ff", "18ff")      # uint 255
        self.assertDeterministicHex("190100", "190100")  # uint 256 needs ai=25
        self.assertDeterministicHex("1a00010000", "1a00010000")  # uint 65536
        self.assertDeterministicHex("1b0000000100000000", "1b0000000100000000")
        self.assertDeterministicHex("20", "20")          # nint -1
        self.assertDeterministicHex("37", "37")          # nint -24
        self.assertDeterministicHex("3818", "3818")      # nint -25, arg 24

    def test_non_minimal_uint_flagged_and_canonicalized(self):
        for raw, canon in (
            ("1805", "05"),
            ("190005", "05"),
            ("1a00000005", "05"),
            ("1b0000000000000005", "05"),
        ):
            with self.subTest(raw=raw):
                rep = verify_cbor(hx(raw))
                self.assertTrue(rep["well_formed"])
                self.assertFalse(rep["deterministic"])
                self.assertIn("NON_MINIMAL_ARG", code_set(rep))
                self.assertEqual(rep["canonical_hex"], canon)
                self.assertTrue(verify_cbor(hx(canon))["deterministic"])

    def test_non_minimal_negative_int_flagged(self):
        rep = verify_cbor(hx("3805"))  # MT1 ai24 arg 5 -> -6
        self.assertIn("NON_MINIMAL_ARG", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "25")  # shortest head for arg 5

    def test_non_minimal_length_and_tag_argument_flagged(self):
        rep = verify_cbor(hx("780161"))  # tstr "a" with length 1 in ai24 form
        self.assertIn("NON_MINIMAL_ARG", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "6161")

        rep = verify_cbor(hx("d80101"))  # tag 1 with tag number in ai24 form
        self.assertIn("NON_MINIMAL_ARG", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "c101")


class TestIndefiniteLength(unittest.TestCase):
    def test_indefinite_map(self):
        rep = verify_cbor(hx("bf0102ff"))  # {1: 2}
        self.assertIn("INDEFINITE_LENGTH", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "a10102")
        self.assertTrue(verify_cbor(hx("a10102"))["deterministic"])

    def test_indefinite_array(self):
        rep = verify_cbor(hx("9f0102ff"))  # [1, 2]
        self.assertIn("INDEFINITE_LENGTH", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "820102")

    def test_indefinite_text_string_chunks_concatenated(self):
        rep = verify_cbor(hx("7f61616162ff"))  # chunks "a" + "b" -> "ab"
        self.assertIn("INDEFINITE_LENGTH", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "626162")

    def test_indefinite_byte_string_chunks_concatenated(self):
        rep = verify_cbor(hx("5f41014102ff"))  # chunks 0x01, 0x02
        self.assertIn("INDEFINITE_LENGTH", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "420102")

    def test_indefinite_nested_inside_definite_container(self):
        rep = verify_cbor(hx("a1019f01ff"))  # {1: [1]} with indef array
        self.assertEqual(codes(rep).count("INDEFINITE_LENGTH"), 1)
        self.assertEqual(rep["canonical_hex"], "a1018101")


class TestFloats(unittest.TestCase):
    def test_half_precision_supported_and_canonical(self):
        rep = verify_cbor(hx(f16(1.5)))
        self.assertTrue(rep["deterministic"], rep["violations"])
        self.assertEqual(rep["canonical_hex"], f16(1.5))

    def test_float32_shrinks_to_half_when_lossless(self):
        rep = verify_cbor(hx(f32(1.5)))
        self.assertIn("NON_MINIMAL_FLOAT", code_set(rep))
        self.assertEqual(rep["canonical_hex"], f16(1.5))

    def test_float64_shrinks_to_half_when_lossless(self):
        rep = verify_cbor(hx(f64(1.5)))
        self.assertIn("NON_MINIMAL_FLOAT", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "f93e00")

    def test_float64_shrinks_to_single_when_half_does_not_fit(self):
        raw = f64(100000.0)  # exactly representable in binary32, not binary16
        rep = verify_cbor(hx(raw))
        self.assertIn("NON_MINIMAL_FLOAT", code_set(rep))
        self.assertEqual(rep["canonical_hex"], f32(100000.0))
        self.assertTrue(verify_cbor(hx(f32(100000.0)))["deterministic"])

    def test_float64_kept_when_narrower_form_is_lossy(self):
        raw = f64(0.1)  # neither binary16 nor binary32 equals this f64 exactly
        rep = verify_cbor(hx(raw))
        self.assertTrue(rep["deterministic"], rep["violations"])
        self.assertEqual(rep["canonical_hex"], raw)

    def test_negative_zero_compressed_but_sign_preserved(self):
        rep = verify_cbor(hx(f64(-0.0)))
        self.assertIn("NON_MINIMAL_FLOAT", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "f98000")  # binary16 -0.0
        canonical_value = struct.unpack(">e", hx("8000"))[0]
        self.assertEqual(canonical_value, 0.0)
        self.assertLess(math.copysign(1.0, canonical_value), 0)
        self.assertTrue(verify_cbor(hx("f98000"))["deterministic"])

        plus = verify_cbor(hx(f64(0.0)))
        self.assertEqual(plus["canonical_hex"], "f90000")
        self.assertTrue(verify_cbor(hx("f90000"))["deterministic"])

    def test_all_nan_variants_become_canonical_nan(self):
        for raw in (
            f64(float("nan")),                 # binary64 quiet NaN, payload 0
            f32(float("nan")),                 # binary32 quiet NaN
            "f97e01",                          # binary16 NaN with payload
            "fbfff8000000000000",              # binary64 negative NaN
            "fa7fc00000",                      # binary32 quiet NaN explicit
        ):
            with self.subTest(raw=raw):
                rep = verify_cbor(hx(raw))
                self.assertIn("NON_CANONICAL_NAN", code_set(rep))
                self.assertNotIn("NON_MINIMAL_FLOAT", code_set(rep))
                self.assertEqual(rep["canonical_hex"], "f97e00")
                again = verify_cbor(hx("f97e00"))
                self.assertTrue(again["deterministic"])
                self.assertEqual(again["canonical_hex"], "f97e00")

    def test_canonical_nan_accepted(self):
        rep = verify_cbor(hx("f97e00"))
        self.assertTrue(rep["deterministic"], rep["violations"])


class TestMapOrderingAndDuplicates(unittest.TestCase):
    def test_bytewise_sorted_map_is_deterministic(self):
        # Keys: uint 1 (encoded 0x01...) then "a" (encoded 0x61...).
        rep = verify_cbor(hx("a20102616103"))
        self.assertTrue(rep["deterministic"], rep["violations"])
        self.assertEqual(rep["canonical_hex"], "a20102616103")

    def test_length_first_order_trap_is_detected(self):
        # Input order: null key (single byte 0xf6) then uint 100 key
        # (two bytes 0x18 0x64).  Length-first sorting would keep this
        # order; bytewise lexicographic order puts 0x18.. before 0xf6.
        rep = verify_cbor(hx("a2f601186402"))
        self.assertIn("UNSORTED_MAP_KEYS", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "a2186402f601")
        self.assertTrue(verify_cbor(hx("a2186402f601"))["deterministic"])

    def test_three_key_fixture_style_order(self):
        # Order in stream: -1 (0x20), 100 (0x18 0x64), "ai" (0x62...).
        rep = verify_cbor(hx("a3200118640262616903"))
        self.assertIn("UNSORTED_MAP_KEYS", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "a3186402200162616903")

    def test_unsorted_map_nested_in_array_is_detected(self):
        rep = verify_cbor(hx("81a2f601186402"))
        self.assertIn("UNSORTED_MAP_KEYS", code_set(rep))
        self.assertEqual(rep["canonical_hex"], "81a2186402f601")

    def test_duplicate_integer_keys(self):
        rep = verify_cbor(hx("a201020103"))  # {1: 2, 1: 3}
        self.assertTrue(rep["well_formed"])
        self.assertFalse(rep["deterministic"])
        self.assertIn("DUPLICATE_MAP_KEY", code_set(rep))
        self.assertEqual(rep["canonical_bytes"], 0)
        self.assertIsNone(rep["canonical_hex"])
        self.assertIsNone(rep["canonical_sha256"])

    def test_duplicate_string_keys(self):
        rep = verify_cbor(hx("a2616101616102"))  # {"a": 1, "a": 2}
        self.assertIn("DUPLICATE_MAP_KEY", code_set(rep))
        self.assertIsNone(rep["canonical_hex"])

    def test_duplicate_keys_through_different_encodings(self):
        # Key 5 appears as non-minimal 18 05 and minimal 05: semantically
        # the same canonical key -> duplicate, and the non-minimality is
        # reported too.
        rep = verify_cbor(hx("a21805010502"))
        self.assertIn("DUPLICATE_MAP_KEY", code_set(rep))
        self.assertIn("NON_MINIMAL_ARG", code_set(rep))
        self.assertIsNone(rep["canonical_hex"])

    def test_integer_and_float_same_value_are_distinct_keys(self):
        # 1 (uint, canonical 0x01) and 1.0 (float -> f16 0xf93e00) are
        # different major types and therefore different map keys.
        rep = verify_cbor(hx("a20102f93e0003"))
        self.assertTrue(rep["well_formed"])
        self.assertNotIn("DUPLICATE_MAP_KEY", code_set(rep))
        self.assertTrue(rep["deterministic"], rep["violations"])
        self.assertEqual(rep["canonical_hex"], "a20102f93e0003")


class TestMalformed(unittest.TestCase):
    def assertMalformedHex(self, cbor_hex, **case_kwargs):
        with self.assertRaises(CborError):
            verify_cbor(hx(cbor_hex))
        case = {"name": "malformed", "cbor_hex": cbor_hex, **case_kwargs}
        rep = evaluate_case(case)
        self.assertFalse(rep["well_formed"])
        self.assertFalse(rep["deterministic"])
        self.assertTrue(rep["error"])
        self.assertEqual(rep["violations"], [])
        self.assertIsNone(rep["canonical_hex"])
        self.assertIsNone(rep["canonical_sha256"])
        self.assertIsNone(rep["summary"])
        return rep

    def test_truncated_string_raises(self):
        with self.assertRaises(CborError):
            verify_cbor(hx("646162"))

    def test_truncated_argument_and_float(self):
        self.assertMalformedHex("18")            # ai=24 without argument byte
        self.assertMalformedHex("fb00")          # binary64 needs 8 bytes
        self.assertMalformedHex("61")            # tstr length 1 without payload

    def test_trailing_bytes_rejected(self):
        self.assertMalformedHex("0102")

    def test_reserved_additional_info(self):
        self.assertMalformedHex("1c")            # MT0 ai 28
        self.assertMalformedHex("fc")            # MT7 ai 28
        self.assertMalformedHex("fd")            # MT7 ai 29
        self.assertMalformedHex("fe")            # MT7 ai 30

    def test_stray_break_marker(self):
        self.assertMalformedHex("ff")

    def test_illegal_simple_values(self):
        self.assertMalformedHex("f818")          # simple 24 (reserved 24..31)
        self.assertMalformedHex("f81f")          # simple 31 (reserved)
        self.assertMalformedHex("f805")          # extended form of direct simple 5
        self.assertMalformedHex("f814")          # extended form of false

    def test_legal_extended_simple_value(self):
        rep = verify_cbor(hx("f820"))            # simple 32 -> shortest f8 20
        self.assertTrue(rep["deterministic"], rep["violations"])
        self.assertEqual(rep["canonical_hex"], "f820")
        rep = verify_cbor(hx("f3"))             # direct simple 19
        self.assertEqual(rep["canonical_hex"], "f3")

    def test_fixed_constants(self):
        for raw, kind in (("f4", "bool"), ("f5", "bool"), ("f6", "null"), ("f7", "undefined")):
            rep = verify_cbor(hx(raw))
            self.assertTrue(rep["deterministic"], rep["violations"])
            self.assertEqual(rep["canonical_hex"], raw)
            self.assertEqual(rep["summary"]["root_type"], kind)

    def test_invalid_utf8_rejected(self):
        self.assertMalformedHex("61ff")          # 0xff is never valid UTF-8
        self.assertMalformedHex("62c328")        # truncated multi-byte sequence

    def test_odd_indefinite_map(self):
        self.assertMalformedHex("bf01ff")        # key without value then break

    def test_unterminated_indefinite_map(self):
        self.assertMalformedHex("bf0102")       # no break marker at end

    def test_invalid_hex_case(self):
        rep = evaluate_case({"name": "bad-hex", "cbor_hex": "zzzz"})
        self.assertFalse(rep["well_formed"])
        self.assertIn("hexadecimal", rep["error"])
        self.assertIsNone(rep["canonical_hex"])

    def test_missing_cbor_hex_raises(self):
        with self.assertRaises(CborError):
            evaluate_case({"name": "no-hex"})


class TestEncodeDeterministic(unittest.TestCase):
    def test_ir_nodes(self):
        self.assertEqual(encode_deterministic(("uint", 5)), hx("05"))
        self.assertEqual(encode_deterministic(("uint", 24)), hx("1818"))
        self.assertEqual(encode_deterministic(("nint", -1)), hx("20"))
        self.assertEqual(encode_deterministic(("nint", -6)), hx("25"))
        self.assertEqual(encode_deterministic(("tstr", "abc")), hx("63616263"))
        self.assertEqual(encode_deterministic(("bstr", b"\x01\x02")), hx("420102"))
        self.assertEqual(encode_deterministic(("array", [("uint", 1), ("uint", 2)])),
                         hx("820102"))
        self.assertEqual(
            encode_deterministic(("map", [
                (("null", None), ("uint", 1)),
                (("uint", 100), ("uint", 2)),
            ])),
            hx("a2186402f601"),
        )
        self.assertEqual(encode_deterministic(("tag", 1, ("float", 1.5))), hx("c1f93e00"))
        self.assertEqual(encode_deterministic(("float", float("nan"))), hx("f97e00"))
        self.assertEqual(encode_deterministic(("float", -0.0)), hx("f98000"))
        self.assertEqual(encode_deterministic(("bool", True)), hx("f5"))
        self.assertEqual(encode_deterministic(("simple", 32)), hx("f820"))

    def test_native_python_values(self):
        # README canonical example: {"a": 1, "b": [2, 3]}
        self.assertEqual(
            encode_deterministic({"a": 1, "b": [2, 3]}),
            hx("a26161016162820203"),
        )
        self.assertEqual(encode_deterministic([1, -2, 1.5]), hx("830121f93e00"))
        self.assertEqual(encode_deterministic(True), hx("f5"))
        self.assertEqual(encode_deterministic(False), hx("f4"))
        self.assertEqual(encode_deterministic(None), hx("f6"))
        self.assertEqual(encode_deterministic("é"), hx("62c3a9"))
        self.assertEqual(encode_deterministic(b"\x00\xff"), hx("4200ff"))
        self.assertEqual(encode_deterministic((1, 2)), hx("820102"))
        # Native dict uses the same bytewise key ordering fix.
        self.assertEqual(
            encode_deterministic({None: 1, 100: 2}),
            hx("a2186402f601"),
        )

    def test_unknown_node_and_value_raise(self):
        with self.assertRaises(CborError):
            encode_deterministic(("unknown-kind", 1))
        with self.assertRaises(CborError):
            encode_deterministic(object())


class TestCanonicalStabilityProperty(unittest.TestCase):
    def test_canonical_outputs_are_fixed_points(self):
        vectors = [
            "05", "1818", "20", "a26161016162820203",
            "a3186483f93e00f98000f97e002005626169c1fb41d452d9ec200000",
            "f97e00", "f98000", "f820", "c1fb41d452d9ec200000",
            "a20102f93e0003",
        ]
        for raw in vectors:
            with self.subTest(raw=raw):
                rep = verify_cbor(hx(raw))
                self.assertTrue(rep["deterministic"], rep["violations"])
                self.assertEqual(rep["canonical_hex"], raw)


if __name__ == "__main__":
    unittest.main()
