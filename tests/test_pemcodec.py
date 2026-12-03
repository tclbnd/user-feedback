"""Automated tests for the strict RFC 4648 codec and RFC 7468 PEM parser.

Covers every fault point reproduced by
``fixtures/strict_rfc4648_7468.json`` plus the rules documented in
``README.md``:

* Base16 case policy and odd-length handling,
* Base32 / Base32hex alphabet isolation and case folding,
* Base64 / Base64url alphabet isolation and case sensitivity,
* contiguous-suffix padding and the three padding strategies,
* RFC 4648 §3.5 non-canonical trailing bits,
* strict PEM line splitting, label grammar, state-machine error codes,
* body character / line-length constraints and Base64 error mapping,
* 64-column re-wrapping, EOL handling and multi-block re-encoding,
* case schema validation and the ``pem_check`` CLI exit contract.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Allow both ``python3 -m unittest discover -s tests`` and
# ``python3 tests/test_pemcodec.py`` from the repository root.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pemcodec import (  # noqa: E402
    PemCodecError,
    decode_bytes,
    encode_bytes,
    evaluate_case,
    parse_pem,
    reencode_pem,
)

FIXTURES = ROOT / "fixtures"
STRICT_FIXTURE = FIXTURES / "strict_rfc4648_7468.json"
BASIC_FIXTURE = FIXTURES / "basic_codec.json"

B64_BEGIN = "-----BEGIN CERTIFICATE-----"
B64_END = "-----END CERTIFICATE-----"


def load_fixture(path):
    return json.loads(path.read_text(encoding="utf-8"))


def evaluate_fixture(path):
    return evaluate_case(load_fixture(path), default_name=path.stem)


def decode_code(encoding, text, **kwargs):
    result = decode_bytes(encoding, text, **kwargs)
    return None if result["ok"] else result["error_code"]


def parse_code(text, **kwargs):
    result = parse_pem(text, **kwargs)
    return None if result["ok"] else result["error_code"]


class BasicPemCodecTest(unittest.TestCase):
    """Original smoke tests against fixtures/basic_codec.json."""

    def test_basic_encode_and_decode(self):
        case = load_fixture(BASIC_FIXTURE)
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["encoded"], "666F6F")
        self.assertEqual(r[1]["encoded"], "MZXW6===")
        self.assertEqual(r[2]["data_hex"], "666f6f")

    def test_basic_pem_roundtrip(self):
        case = load_fixture(BASIC_FIXTURE)
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[3]["block_count"], 1)
        self.assertEqual(r[3]["blocks"][0]["label"], "CERTIFICATE")
        self.assertEqual(r[4]["pem"], "-----BEGIN CERTIFICATE-----\nZm9v\n-----END CERTIFICATE-----\n")


class StrictFixtureReportTest(unittest.TestCase):
    """The delivered fault-sample fixture must classify every anomaly."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_fixture(STRICT_FIXTURE)
        cls.results = cls.report["results"]

    def test_case_schema_is_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.results), 12)

    def test_base16_odd_length_is_odd_length_not_invalid_char(self):
        r = self.results[0]
        self.assertEqual(r["op"], "decode")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "ODD_LENGTH")

    def test_base16_lowercase_rejected_when_case_sensitive(self):
        r = self.results[1]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_CHAR")

    def test_base32hex_credential_decodes_with_hex_alphabet(self):
        r = self.results[2]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["encoding"], "base32hex")
        self.assertEqual(r["data_hex"], "666f6f626172")  # "foobar"
        self.assertEqual(r["byte_length"], 6)
        self.assertIsNone(r["error_code"])

    def test_base64_non_canonical_tail_rejected(self):
        r = self.results[3]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "NON_CANONICAL_BITS")

    def test_base32_non_canonical_tail_rejected(self):
        r = self.results[4]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "NON_CANONICAL_BITS")

    def test_base64_partial_padding_under_optional_rejected(self):
        r = self.results[5]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_PADDING")

    def test_base64url_unpadded_forbidden_decodes(self):
        r = self.results[6]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data_hex"], "fbfef0")
        self.assertEqual(r["byte_length"], 3)

    def test_mixed_chain_extracts_both_blocks_in_order(self):
        r = self.results[7]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["block_count"], 2)
        blocks = r["blocks"]
        self.assertEqual(blocks[0]["label"], "CERTIFICATE")
        self.assertEqual(blocks[0]["data_hex"], "41" * 60)
        self.assertEqual(blocks[0]["byte_length"], 60)
        self.assertEqual(blocks[0]["line_count"], 2)
        self.assertEqual(blocks[1]["label"], "RSA PUBLIC KEY")
        self.assertEqual(blocks[1]["data_hex"], "01")
        self.assertEqual(blocks[1]["byte_length"], 1)
        self.assertEqual(blocks[1]["line_count"], 1)

    def test_label_mismatch_rejected_without_wrong_payload(self):
        r = self.results[8]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "PEM_LABEL_MISMATCH")
        self.assertEqual(r["blocks"], [])

    def test_unclosed_trailing_boundary_rejected(self):
        r = self.results[9]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "PEM_UNCLOSED_BLOCK")

    def test_pem_non_canonical_body_mapped(self):
        r = self.results[10]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "PEM_NON_CANONICAL_BITS")

    def test_reencode_strips_preamble_and_rewraps(self):
        r = self.results[11]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["block_count"], 2)
        expected = (
            "-----BEGIN CERTIFICATE-----\n"
            + "QUFB" * 16 + "\n"          # 64-column wrapped line
            + "QUFB" * 4 + "\n"          # 16-char remainder
            + "-----END CERTIFICATE-----\n"
            + "-----BEGIN RSA PUBLIC KEY-----\n"
            + "AQ==\n"
            + "-----END RSA PUBLIC KEY-----\n"
        )
        self.assertEqual(r["pem"], expected)


class PemCheckCliTest(unittest.TestCase):
    def run_cli(self, *paths):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "pem_check.py"), *[str(p) for p in paths]],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )

    def test_strict_fixture_command_reproduces_classifications(self):
        proc = self.run_cli(STRICT_FIXTURE)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["name"], "strict_rfc4648_7468")
        self.assertTrue(report["valid"])
        codes = [r.get("error_code") for r in report["results"]]
        self.assertEqual(
            codes,
            [
                "ODD_LENGTH",
                "INVALID_CHAR",
                None,
                "NON_CANONICAL_BITS",
                "NON_CANONICAL_BITS",
                "INVALID_PADDING",
                None,
                None,
                "PEM_LABEL_MISMATCH",
                "PEM_UNCLOSED_BLOCK",
                "PEM_NON_CANONICAL_BITS",
                None,
            ],
        )

    def test_multiple_fixture_arguments(self):
        proc = self.run_cli(BASIC_FIXTURE, STRICT_FIXTURE)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_codec", "strict_rfc4648_7468"])

    def test_no_arguments_exits_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "pem_check.py")],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)

    def test_schema_invalid_case_exits_1_with_report(self):
        payload = {"name": "bad-schema", "operations": [{"op": "decode", "encoding": "base9"}]}
        fd, path = tempfile.mkstemp(suffix=".json", prefix="pemcheck-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            proc = self.run_cli(Path(path))
            self.assertEqual(proc.returncode, 1, proc.stdout)
            reports = json.loads(proc.stdout)
            self.assertEqual(reports[0]["valid"], False)
            self.assertEqual(reports[0]["results"], [])
            self.assertTrue(reports[0]["error"])
        finally:
            os.unlink(path)


class Base16StrictTest(unittest.TestCase):
    def test_encode_uppercase_default_and_lowercase_flag(self):
        self.assertEqual(encode_bytes("base16", "666f6f")["encoded"], "666F6F")
        self.assertEqual(encode_bytes("base16", "666f6f", lowercase=True)["encoded"], "666f6f")
        self.assertEqual(encode_bytes("base16", "")["encoded"], "")

    def test_rfc_vector_roundtrip(self):
        self.assertEqual(decode_bytes("base16", "666F6F")["data_hex"], "666f6f")
        self.assertEqual(decode_bytes("base16", "00FF")["data_hex"], "00ff")

    def test_lowercase_policy(self):
        self.assertEqual(decode_code("base16", "dead", case_insensitive=False), "INVALID_CHAR")
        self.assertEqual(decode_code("base16", "dead"), "INVALID_CHAR")  # default strict
        ok = decode_bytes("base16", "dead", case_insensitive=True)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["data_hex"], "dead")
        # Mixed case folds when requested.
        self.assertEqual(decode_bytes("base16", "DeAdBeEf", case_insensitive=True)["data_hex"], "deadbeef")

    def test_odd_length_reports_odd_length(self):
        self.assertEqual(decode_code("base16", "ABC"), "ODD_LENGTH")
        self.assertEqual(decode_code("base16", "A"), "ODD_LENGTH")
        self.assertEqual(decode_code("base16", "ABCDE"), "ODD_LENGTH")
        # Even length is accepted.
        self.assertTrue(decode_bytes("base16", "ABC1")["ok"])

    def test_character_check_precedes_length_check(self):
        # 'G' is not a hex digit at all, even though the length is odd.
        self.assertEqual(decode_code("base16", "G"), "INVALID_CHAR")
        self.assertEqual(decode_code("base16", "GG"), "INVALID_CHAR")

    def test_padding_and_whitespace_are_invalid_char(self):
        self.assertEqual(decode_code("base16", "66="), "INVALID_CHAR")
        self.assertEqual(decode_code("base16", "66 6f"), "INVALID_CHAR")
        self.assertEqual(decode_code("base16", "66\n6f"), "INVALID_CHAR")
        self.assertEqual(decode_code("base16", "66\t"), "INVALID_CHAR")


class Base32FamilyTest(unittest.TestCase):
    def test_base32_rfc4648_vectors(self):
        vectors = {
            "": "",
            "66": "MY======",
            "666f": "MZXQ====",
            "666f6f": "MZXW6===",
            "666f6f62": "MZXW6YQ=",
            "666f6f6261": "MZXW6YTB",
            "666f6f626172": "MZXW6YTBOI======",
        }
        for data_hex, expected in vectors.items():
            with self.subTest(data_hex=data_hex):
                self.assertEqual(encode_bytes("base32", data_hex)["encoded"], expected)

    def test_base32hex_rfc_vector(self):
        self.assertEqual(
            encode_bytes("base32hex", "666f6f626172")["encoded"],
            "CPNMUOJ1E8======",
        )
        ok = decode_bytes("base32hex", "CPNMUOJ1E8======")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["data_hex"], "666f6f626172")

    def test_alphabets_are_isolated(self):
        # Standard Base32 only allows A-Z and 2-7: hex-only digits fail.
        for text in ("CPNMUOJ1E8======", "MZXW6YTBO8======", "AB0======", "AB9======"):
            self.assertEqual(decode_code("base32", text), "INVALID_CHAR", text)
        # Base32hex only allows 0-9 and A-V: W/X/Y/Z fail.
        for text in ("MZXW6YTBOI======", "AAAAW======", "AAAAZ======"):
            self.assertEqual(decode_code("base32hex", text), "INVALID_CHAR", text)
        # Cross-family symbols never belong to either alphabet.
        self.assertEqual(decode_code("base32", "AB+C======"), "INVALID_CHAR")
        self.assertEqual(decode_code("base32hex", "AB/C======"), "INVALID_CHAR")
        self.assertEqual(decode_code("base32", "AB-======="), "INVALID_CHAR")

    def test_case_folding_only_when_enabled(self):
        self.assertEqual(
            decode_bytes("base32", "mzxw6===", case_insensitive=True)["data_hex"],
            "666f6f",
        )
        self.assertEqual(decode_code("base32", "mzxw6==="), "INVALID_CHAR")
        self.assertEqual(
            decode_bytes("base32hex", "cpnmuoj1e8======", case_insensitive=True)["data_hex"],
            "666f6f626172",
        )
        self.assertEqual(decode_code("base32hex", "cpnmuoj1e8======"), "INVALID_CHAR")

    def test_unpadded_encode_and_forbidden_decode(self):
        encoded = encode_bytes("base32", "666f6f", padding=False)["encoded"]
        self.assertEqual(encoded, "MZXW6")
        ok = decode_bytes("base32", encoded, padding_mode="forbidden")
        self.assertEqual(ok["data_hex"], "666f6f")
        self.assertEqual(decode_code("base32", "MZXW6===", padding_mode="forbidden"), "INVALID_PADDING")


class Base64FamilyTest(unittest.TestCase):
    def test_base64_rfc4648_vectors(self):
        vectors = {
            "": "",
            "66": "Zg==",
            "666f": "Zm8=",
            "666f6f": "Zm9v",
            "666f6f62": "Zm9vYg==",
            "666f6f6261": "Zm9vYmE=",
            "666f6f626172": "Zm9vYmFy",
        }
        for data_hex, expected in vectors.items():
            with self.subTest(data_hex=data_hex):
                self.assertEqual(encode_bytes("base64", data_hex)["encoded"], expected)

    def test_base64url_vector(self):
        self.assertEqual(encode_bytes("base64url", "fbfef0")["encoded"], "-_7w")
        ok = decode_bytes("base64url", "-_7w", padding_mode="forbidden")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["data_hex"], "fbfef0")

    def test_alphabets_are_isolated_even_with_case_insensitive_flag(self):
        # '+' and '/' are standard Base64 only.
        self.assertEqual(decode_code("base64url", "AB+/"), "INVALID_CHAR")
        self.assertEqual(decode_code("base64url", "AB+/", case_insensitive=True), "INVALID_CHAR")
        # '-' and '_' are Base64url only.
        self.assertEqual(decode_code("base64", "AB-_"), "INVALID_CHAR")
        self.assertEqual(decode_code("base64", "AB-_", case_insensitive=True), "INVALID_CHAR")
        # Whitespace is always rejected.
        for encoding, text in (("base64", "Zm 9v"), ("base64", "Zm9v\n"),
                               ("base64url", "-_ 7w"), ("base64url", "-_7w\t")):
            self.assertEqual(decode_code(encoding, text), "INVALID_CHAR", (encoding, text))

    def test_base64_families_are_always_case_sensitive(self):
        strict = decode_bytes("base64", "Zm9v")
        self.assertEqual(strict["data_hex"], "666f6f")
        lowercase = decode_bytes("base64", "zm9v")
        self.assertTrue(lowercase["ok"])
        self.assertEqual(lowercase["data_hex"], "ce6f6f")  # distinct symbols, no folding
        folded = decode_bytes("base64", "zm9v", case_insensitive=True)
        self.assertEqual(folded["data_hex"], lowercase["data_hex"])


class PaddingStrategyTest(unittest.TestCase):
    def test_required_mode_enforces_exact_counts(self):
        self.assertTrue(decode_bytes("base64", "Zm9v")["ok"])          # r=0 -> 0 pads
        self.assertTrue(decode_bytes("base64", "Zg==")["ok"])          # r=2 -> 2 pads
        self.assertTrue(decode_bytes("base64", "Zm8=")["ok"])           # r=3 -> 1 pad
        self.assertEqual(decode_code("base64", "Zg="), "INVALID_PADDING")   # 1 pad for r=2
        self.assertEqual(decode_code("base64", "Zg==="), "INVALID_PADDING")  # excess
        self.assertEqual(decode_code("base64", "AAAA="), "INVALID_PADDING")  # r=0 but pad

    def test_forbidden_mode_rejects_any_padding(self):
        self.assertTrue(decode_bytes("base64", "Zm9v", padding_mode="forbidden")["ok"])
        self.assertTrue(decode_bytes("base64", "Zg", padding_mode="forbidden")["ok"])
        self.assertEqual(decode_code("base64", "Zg==", padding_mode="forbidden"), "INVALID_PADDING")
        self.assertEqual(decode_code("base32", "MZXW6===", padding_mode="forbidden"), "INVALID_PADDING")

    def test_optional_mode_accepts_zero_or_exact_only(self):
        for text in ("Zg", "Zg==", "Zm8", "Zm8="):
            self.assertTrue(decode_bytes("base64", text, padding_mode="optional")["ok"], text)
        # README examples of partial / excess padding.
        self.assertEqual(decode_code("base64", "Zg=", padding_mode="optional"), "INVALID_PADDING")
        self.assertEqual(decode_code("base64", "AAAA=", padding_mode="optional"), "INVALID_PADDING")
        self.assertEqual(decode_code("base32", "TQ=", padding_mode="optional"), "INVALID_PADDING")
        self.assertEqual(decode_code("base32", "MY===", padding_mode="optional"), "INVALID_PADDING")
        self.assertEqual(decode_code("base32", "AB======", padding_mode="optional"), "NON_CANONICAL_BITS")

    def test_remainder_classes_are_rejected(self):
        # Base64 remainder 1 cannot encode whole octets.
        self.assertEqual(decode_code("base64", "Q", padding_mode="forbidden"), "INVALID_PADDING")
        self.assertEqual(decode_code("base64", "QQQ", padding_mode="required"), "INVALID_PADDING")
        # Base32 remainders 1, 3, 6 are impossible.
        for text in ("A", "ABC", "ABCDEF"):
            self.assertEqual(decode_code("base32", text, padding_mode="forbidden"), "INVALID_PADDING", text)
        # Valid Base32 unpadded remainders 2, 4, 5, 7 with canonical tails.
        for text, length in (("AA", 1), ("AAAA", 2), ("AAAAA", 3), ("AAAAAAA", 4)):
            ok = decode_bytes("base32", text, padding_mode="forbidden")
            self.assertTrue(ok["ok"], (text, ok))
            self.assertEqual(ok["byte_length"], length)

    def test_padding_must_be_contiguous_suffix(self):
        self.assertEqual(decode_code("base64", "AB==C"), "INVALID_PADDING")
        self.assertEqual(decode_code("base64", "AB=CD=="), "INVALID_PADDING")
        self.assertEqual(decode_code("base32", "AB=====C"), "INVALID_PADDING")
        # Padding-only input is never a valid block.
        self.assertEqual(decode_code("base64", "=="), "INVALID_PADDING")

    def test_invalid_padding_mode_is_schema_error(self):
        with self.assertRaises(PemCodecError):
            decode_bytes("base64", "Zm9v", padding_mode="lax")
        report = evaluate_case({"operations": [
            {"op": "decode", "encoding": "base64", "text": "Zm9v", "padding_mode": "lax"}]})
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])


class CanonicalTrailingBitsTest(unittest.TestCase):
    def test_base64_two_char_tail_low_four_bits(self):
        self.assertEqual(decode_code("base64", "AB=="), "NON_CANONICAL_BITS")
        self.assertTrue(decode_bytes("base64", "AA==")["ok"])  # 0x00
        self.assertTrue(decode_bytes("base64", "AQ==")["ok"])  # 0x01, low bits zero
        self.assertEqual(decode_bytes("base64", "AB==", strict_canonical=False)["data_hex"], "00")

    def test_base64_three_char_tail_low_two_bits(self):
        self.assertEqual(decode_code("base64", "AAB="), "NON_CANONICAL_BITS")
        self.assertTrue(decode_bytes("base64", "AAA=")["ok"])
        # Three data chars carry 18 bits -> two complete octets; the low
        # two unused bits are discarded when strict checking is off.
        self.assertEqual(decode_bytes("base64", "AAB=", strict_canonical=False)["data_hex"], "0000")

    def test_base32_tail_widths(self):
        # 2-char tail: low 2 bits of last symbol.
        self.assertEqual(decode_code("base32", "AB======"), "NON_CANONICAL_BITS")
        self.assertTrue(decode_bytes("base32", "AA======")["ok"])
        self.assertEqual(decode_bytes("base32", "AB======", strict_canonical=False)["data_hex"], "00")
        # 4-char tail: low 4 bits (4 data chars + 4 padding).
        self.assertEqual(decode_code("base32", "AAAB===="), "NON_CANONICAL_BITS")
        self.assertEqual(decode_bytes("base32", "AAAA====")["data_hex"], "0000")
        # 5-char tail: low 1 bit (5 data chars + 3 padding); 25 bits -> 3 bytes.
        self.assertEqual(decode_code("base32", "AAAAB==="), "NON_CANONICAL_BITS")
        self.assertEqual(decode_bytes("base32", "AAAAA===")["data_hex"], "000000")
        # 7-char tail: low 3 bits (7 data chars + 1 padding).
        self.assertEqual(decode_code("base32", "AAAAAAC="), "NON_CANONICAL_BITS")  # C=2 low3=010
        self.assertEqual(decode_bytes("base32", "AAAAAAA=")["data_hex"], "00000000")

    def test_non_canonical_flag_false_discards_bits_everywhere(self):
        cases = [
            ("base64", "AB==", "00"),
            ("base64", "AAB=", "0000"),
            ("base32", "AB======", "00"),
            ("base32", "AAAB====", "0000"),
            ("base32", "AAAAB===", "000000"),
            ("base32", "AAAAAAC=", "00000000"),
        ]
        for encoding, text, expected_hex in cases:
            ok = decode_bytes(encoding, text, strict_canonical=False)
            self.assertTrue(ok["ok"], (encoding, text, ok))
            self.assertEqual(ok["data_hex"], expected_hex, (encoding, text))


class PemParsingTest(unittest.TestCase):
    def test_single_block_basic(self):
        r = parse_pem(B64_BEGIN + "\nZm9v\n" + B64_END + "\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["block_count"], 1)
        self.assertEqual(r["blocks"][0], {
            "label": "CERTIFICATE", "data_hex": "666f6f", "byte_length": 3, "line_count": 1})

    def test_empty_zero_line_body_allowed(self):
        r = parse_pem(B64_BEGIN + "\n" + B64_END + "\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["blocks"][0]["data_hex"], "")
        self.assertEqual(r["blocks"][0]["byte_length"], 0)
        self.assertEqual(r["blocks"][0]["line_count"], 0)

    def test_explanatory_text_outside_blocks_is_skipped(self):
        text = "This is a preamble line.\nSecond preamble line.\n"
        r = parse_pem(text)
        self.assertTrue(r["ok"])
        self.assertEqual(r["blocks"], [])
        self.assertEqual(r["block_count"], 0)

    def test_multiple_blocks_with_notes_and_mixed_eol(self):
        text = (
            "Issuer: Demo Root CA\r\n"
            + B64_BEGIN + "\r\n"
            + "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB\r\n"
            + "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB\r\n"
            + B64_END + "\r\n"
            "Intermediate separator note\n"
            "-----BEGIN RSA PUBLIC KEY-----\n"
            "AQ==\n"
            "-----END RSA PUBLIC KEY-----\n"
            "Trailing text ignored\n"
        )
        r = parse_pem(text)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["block_count"], 2)
        self.assertEqual(r["blocks"][0]["label"], "CERTIFICATE")
        self.assertEqual(r["blocks"][0]["byte_length"], 60)
        self.assertEqual(r["blocks"][0]["line_count"], 2)
        self.assertEqual(r["blocks"][1]["label"], "RSA PUBLIC KEY")
        self.assertEqual(r["blocks"][1]["data_hex"], "01")

    def test_crlf_only_and_lf_only_are_accepted(self):
        crlf = B64_BEGIN + "\r\nZm9v\r\n" + B64_END + "\r\n"
        self.assertTrue(parse_pem(crlf)["ok"])
        lf = B64_BEGIN + "\nZm9v\n" + B64_END + "\n"
        self.assertTrue(parse_pem(lf)["ok"])

    def test_bare_cr_inside_block_is_newline_error(self):
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v\r" + B64_END + "\n"),
                         "PEM_INVALID_NEWLINE")
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v\n" + B64_END + "\r"),
                         "PEM_INVALID_NEWLINE")  # bare CR on closing boundary at EOF
        self.assertEqual(parse_code(B64_BEGIN + "\rZm9v\n" + B64_END + "\n"),
                         "PEM_INVALID_NEWLINE")

    def test_bare_cr_in_skipped_preamble_is_tolerated(self):
        text = "preamble with bare CR\there\rnote\n" + B64_BEGIN + "\nZm9v\n" + B64_END + "\n"
        # The '\t' and '\r' live in explanatory text; the block itself is clean.
        r = parse_pem(text)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["block_count"], 1)

    def test_other_unicode_line_separators_are_not_split(self):
        # U+2028 and vertical tab stay inside the body line and fail charset.
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v" + chr(0x2028) + "\n" + B64_END + "\n"),
                         "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v" + chr(0x0B) + "\n" + B64_END + "\n"),
                         "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v" + chr(0x0C) + "\n" + B64_END + "\n"),
                         "PEM_INVALID_BODY")

    def test_valid_label_grammar(self):
        for label in ("CERTIFICATE", "RSA PUBLIC KEY", "X-Y", "A B-C",
                      "EC PARAMETERS", "A+B/C:123"):
            begin = "-----BEGIN " + label + "-----"
            end = "-----END " + label + "-----"
            r = parse_pem(begin + "\nZm9v\n" + end + "\n")
            self.assertTrue(r["ok"], (label, r))
            self.assertEqual(r["blocks"][0]["label"], label)

    def test_invalid_labels_rejected(self):
        invalid_lines = [
            "-----BEGIN -----\n",                       # empty label
            B64_BEGIN + " \n",                          # trailing whitespace on boundary
            " " + B64_BEGIN + "\n",                    # leading whitespace
            "-----BEGIN CERTIFICATE-----\t\n",         # trailing tab
            "-----BEGIN CERTIFICATE" + chr(0xE9) + "-----\n",  # non-ASCII label
            "-----BEGIN A  B-----\n",                   # double space separator
            "-----BEGIN A--B-----\n",                   # double hyphen separator
            "-----BEGIN CERT-\n",                       # trailing hyphen
            "-----BEGIN -CERT-----\n",                  # leading hyphen
            "-----BEGIN A - B-----\n",                  # space + hyphen double separator
            "-----BEGIN CERTIFICATE----\n",             # only four closing dashes
            "-----BEGIN CERTIFICATE\n",                 # missing closing dashes
        ]
        for line in invalid_lines:
            text = line + "Zm9v\n" + B64_END + "\n"
            self.assertEqual(parse_code(text), "PEM_INVALID_LABEL", line)

    def test_unexpected_end_outside_block(self):
        self.assertEqual(parse_code(B64_END + "\n"), "PEM_UNEXPECTED_END")
        self.assertEqual(parse_code("some note\n" + B64_END + "\n"), "PEM_UNEXPECTED_END")

    def test_nested_begin_is_unclosed_block(self):
        text = B64_BEGIN + "\n" + B64_BEGIN + "\nZm9v\n" + B64_END + "\n"
        self.assertEqual(parse_code(text), "PEM_UNCLOSED_BLOCK")

    def test_eof_without_end_is_unclosed(self):
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v\n"), "PEM_UNCLOSED_BLOCK")
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v"), "PEM_UNCLOSED_BLOCK")
        self.assertEqual(parse_code(B64_BEGIN + "\n"), "PEM_UNCLOSED_BLOCK")

    def test_label_mismatch(self):
        text = B64_BEGIN + "\nZm9v\n-----END PUBLIC KEY-----\n"
        self.assertEqual(parse_code(text), "PEM_LABEL_MISMATCH")
        r = parse_pem(text)
        self.assertFalse(r["ok"])
        self.assertEqual(r["blocks"], [])

    def test_body_line_constraints(self):
        self.assertEqual(parse_code(B64_BEGIN + "\n\n" + B64_END + "\n"), "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\n   \n" + B64_END + "\n"), "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\n\t\n" + B64_END + "\n"), "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\n@@@\n" + B64_END + "\n"), "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v \n" + B64_END + "\n"), "PEM_INVALID_BODY")
        self.assertEqual(parse_code(B64_BEGIN + "\nZm9v!\n" + B64_END + "\n"), "PEM_INVALID_BODY")

    def test_max_line_length_default_and_custom(self):
        self.assertEqual(parse_code(B64_BEGIN + "\n" + "A" * 65 + "\n" + B64_END + "\n"),
                         "PEM_LINE_TOO_LONG")
        r = parse_pem(B64_BEGIN + "\n" + "A" * 64 + "\n" + B64_END + "\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["blocks"][0]["byte_length"], 48)
        self.assertTrue(parse_pem(B64_BEGIN + "\nZm9v\n" + B64_END + "\n", max_line_length=4)["ok"])
        self.assertEqual(
            parse_code(B64_BEGIN + "\nZm9vX\n" + B64_END + "\n", max_line_length=4),
            "PEM_LINE_TOO_LONG",
        )
        self.assertEqual(
            parse_code(B64_BEGIN + "\n" + "A" * 5 + "\n" + B64_END + "\n", max_line_length=4),
            "PEM_LINE_TOO_LONG",
        )

    def test_decode_errors_map_to_pem_codes(self):
        self.assertEqual(parse_code(B64_BEGIN + "\nZg=\n" + B64_END + "\n"),
                         "PEM_INVALID_PADDING")
        self.assertEqual(parse_code(B64_BEGIN + "\nAB==\n" + B64_END + "\n"),
                         "PEM_NON_CANONICAL_BITS")
        # strict_canonical=false accepts the non-canonical body and drops bits.
        r = parse_pem(B64_BEGIN + "\nAB==\n" + B64_END + "\n", strict_canonical=False)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["blocks"][0]["data_hex"], "00")

    def test_failure_result_shape(self):
        r = parse_pem(B64_BEGIN + "\nZm9v\n-----END OTHER-----\n")
        self.assertFalse(r["ok"])
        self.assertEqual(r["block_count"], 0)
        self.assertEqual(r["blocks"], [])
        self.assertEqual(r["error_code"], "PEM_LABEL_MISMATCH")


class PemReencodeTest(unittest.TestCase):
    def test_canonical_default_wrap_and_eol(self):
        source = B64_BEGIN + "\nZm9v\n" + B64_END + "\n"
        r = reencode_pem(source)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["pem"], source)  # already canonical 4-char body

    def test_wrapping_at_64_columns(self):
        # 60 zero bytes -> 80 base64 chars -> 64 + 16.
        body = "QUFB" * 20
        source = B64_BEGIN + "\n" + body[:40] + "\n" + body[40:] + "\n" + B64_END + "\n"
        r = reencode_pem(source, line_width=64, eol="\n")
        self.assertTrue(r["ok"], r)
        lines = r["pem"].split("\n")
        self.assertEqual(lines[0], B64_BEGIN)
        self.assertEqual(len(lines[1]), 64)
        self.assertEqual(lines[1], "QUFB" * 16)
        self.assertEqual(lines[2], "QUFB" * 4)
        self.assertEqual(lines[3], B64_END)
        self.assertEqual(lines[4], "")

    def test_custom_line_width(self):
        # 6 bytes -> 8 base64 chars; 7 bytes -> 12 chars -> chunks 8 + 4.
        source = B64_BEGIN + "\n" + encode_bytes("base64", "00" * 7)["encoded"] + "\n" + B64_END + "\n"
        r = reencode_pem(source, line_width=8)
        self.assertTrue(r["ok"], r)
        body_lines = r["pem"].split("\n")[1:-2]
        self.assertEqual([len(line) for line in body_lines], [8, 4])
        for line in body_lines:
            self.assertEqual(len(line) % 4, 0)

    def test_crlf_eol_terminates_every_line(self):
        r = reencode_pem(B64_BEGIN + "\nZm9v\n" + B64_END + "\n", eol="\r\n")
        self.assertEqual(
            r["pem"],
            "-----BEGIN CERTIFICATE-----\r\nZm9v\r\n-----END CERTIFICATE-----\r\n",
        )
        self.assertNotIn("\n", r["pem"].replace("\r\n", ""))

    def test_strips_non_block_text_and_concatenates_blocks(self):
        source = (
            "preamble note\n"
            + B64_BEGIN + "\nZm9v\n" + B64_END + "\n"
            + "between blocks\n"
            + "-----BEGIN RSA PUBLIC KEY-----\nAQ==\n-----END RSA PUBLIC KEY-----\n"
            + "epilogue\n"
        )
        r = reencode_pem(source)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["block_count"], 2)
        self.assertEqual(
            r["pem"],
            "-----BEGIN CERTIFICATE-----\nZm9v\n-----END CERTIFICATE-----\n"
            "-----BEGIN RSA PUBLIC KEY-----\nAQ==\n-----END RSA PUBLIC KEY-----\n",
        )

    def test_empty_block_reencodes_without_body_lines(self):
        r = reencode_pem(B64_BEGIN + "\n" + B64_END + "\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["pem"], B64_BEGIN + "\n" + B64_END + "\n")

    def test_parse_failure_propagates(self):
        r = reencode_pem(B64_BEGIN + "\nZm9v\n-----END PUBLIC KEY-----\n")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "PEM_LABEL_MISMATCH")
        r2 = reencode_pem(B64_BEGIN + "\nZm9v\n")
        self.assertEqual(r2["error_code"], "PEM_UNCLOSED_BLOCK")

    def test_reencode_roundtrip_and_idempotence(self):
        source = (
            "Issuer: Demo Root CA\r\n"
            "-----BEGIN CERTIFICATE-----\r\n" + ("QUFB" * 10) + "\r\n" + ("QUFB" * 10) + "\r\n"
            + B64_END.replace("CERTIFICATE", "CERTIFICATE") + "\r\n"
            "note\n"
            "-----BEGIN RSA PUBLIC KEY-----\nAQ==\n-----END RSA PUBLIC KEY-----\n"
        )
        first = reencode_pem(source)
        self.assertTrue(first["ok"], first)
        parsed_again = parse_pem(first["pem"])
        self.assertTrue(parsed_again["ok"])
        self.assertEqual(parsed_again["block_count"], 2)
        second = reencode_pem(first["pem"])
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["pem"], first["pem"])


class SchemaValidationTest(unittest.TestCase):
    def assert_invalid_case(self, case):
        report = evaluate_case(case, default_name="unit")
        self.assertFalse(report["valid"], case)
        self.assertEqual(report["results"], [])
        self.assertIsInstance(report["error"], str)
        self.assertTrue(report["error"])

    def test_invalid_cases(self):
        invalid = [
            {},
            {"operations": "nope"},
            {"operations": [{"op": "unknown"}]},
            {"operations": [{"op": "decode"}]},
            {"operations": [{"op": "decode", "encoding": "base9", "text": "x"}]},
            {"operations": [{"op": "decode", "encoding": "base64", "text": 123}]},
            {"operations": [{"op": "decode", "encoding": "base64", "text": "x", "padding_mode": "odd"}]},
            {"operations": [{"op": "decode", "encoding": "base64", "text": "x", "case_insensitive": 1}]},
            {"operations": [{"op": "decode", "encoding": "base64", "text": "x", "strict_canonical": "yes"}]},
            {"operations": [{"op": "encode", "encoding": "base16"}]},
            {"operations": [{"op": "encode", "encoding": "base16", "data_hex": "abc"}]},
            {"operations": [{"op": "encode", "encoding": "base16", "data_hex": "66 6f"}]},
            {"operations": [{"op": "encode", "encoding": "base16", "data_hex": "zz"}]},
            {"operations": [{"op": "encode", "encoding": "base64", "data_hex": "00", "padding": 1}]},
            {"operations": [{"op": "parse_pem"}]},
            {"operations": [{"op": "parse_pem", "text": "x", "max_line_length": 3}]},
            {"operations": [{"op": "parse_pem", "text": "x", "max_line_length": 64.0}]},
            {"operations": [{"op": "parse_pem", "text": "x", "max_line_length": True}]},
            {"operations": [{"op": "parse_pem", "text": "x", "strict_canonical": 0}]},
            {"operations": [{"op": "reencode_pem", "text": "x", "line_width": 6}]},
            {"operations": [{"op": "reencode_pem", "text": "x", "line_width": 3}]},
            {"operations": [{"op": "reencode_pem", "text": "x", "line_width": False}]},
            {"operations": [{"op": "reencode_pem", "text": "x", "eol": "\n\r"}]},
            {"operations": [{"op": "reencode_pem", "text": "x", "eol": "CRLF"}]},
            {"operations": ["not-an-operation-object"]},
        ]
        for case in invalid:
            with self.subTest(case=case):
                self.assert_invalid_case(case)

    def test_all_valid_optional_fields_accepted(self):
        case = {"operations": [
            {"op": "encode", "encoding": "base32hex", "data_hex": "666f6f", "padding": False, "lowercase": True},
            {"op": "decode", "encoding": "base64url", "text": "-_8", "padding_mode": "optional",
             "case_insensitive": False, "strict_canonical": False},
            {"op": "parse_pem", "text": B64_BEGIN + "\nZm9v\n" + B64_END + "\n",
             "strict_canonical": True, "max_line_length": 64},
            {"op": "reencode_pem", "text": B64_BEGIN + "\nZm9v\n" + B64_END + "\n",
             "strict_canonical": True, "max_line_length": 64, "line_width": 4, "eol": "\r\n"},
        ]}
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        self.assertEqual(len(report["results"]), 4)

    def test_direct_functions_raise_on_bad_schema(self):
        with self.assertRaises(PemCodecError):
            encode_bytes("base9", "00")
        with self.assertRaises(PemCodecError):
            encode_bytes("base16", "abc")
        with self.assertRaises(PemCodecError):
            decode_bytes("base64", "x", padding_mode="weird")
        with self.assertRaises(PemCodecError):
            parse_pem("x", max_line_length=2)
        with self.assertRaises(PemCodecError):
            parse_pem("x", max_line_length=True)
        with self.assertRaises(PemCodecError):
            reencode_pem("x", line_width=6)
        with self.assertRaises(PemCodecError):
            reencode_pem("x", eol="\r")
        with self.assertRaises(PemCodecError):
            parse_pem(123)


if __name__ == "__main__":
    unittest.main()

