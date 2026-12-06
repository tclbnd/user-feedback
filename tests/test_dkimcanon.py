"""Unit tests for the RFC 6376 DKIM canonicalization component.

Covers Tag-Value parsing (FWS folding, duplicates, syntax), simple/relaxed
body canonicalization (empty bodies, trailing blank lines, WSP folding,
l= truncation and overflow), header canonicalization, RFC 5.4.2 same-name
header selection, surgical b= removal and signing-input construction.
"""

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dkimcanon_check  # noqa: E402
from dkimcanon import (  # noqa: E402
    build_signing_input,
    canon_body,
    parse_tag_list,
    run_scenario,
)

EMPTY_SHA256_B64 = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="


def sha256_b64(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


# Fixture data mirrored from fixtures/strict_dkimcanon.json.
STRICT_HEADERS = [
    {"name": "Received", "value": " from top.mx\r\n\tby edge1"},
    {"name": "From", "value": " Alice <alice@example.com> "},
    {"name": "Received", "value": " from bottom.mx  by   edge2 "},
]
STRICT_DKIM_VALUE = (
    " v=1; a=rsa-sha256; c=relaxed/relaxed; d=example.com; s=s1;\r\n"
    " h=From:Received:Received:Subject;\r\n"
    " bh=47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=;\r\n"
    " b=SIGDATA=="
)
EXPECTED_STRICT_SIGNING_INPUT = (
    "from: Alice <alice@example.com>\r\n"
    "received: from top.mx by edge1\r\n"
    "received: from bottom.mx by edge2\r\n"
    "dkim-signature: v=1; a=rsa-sha256; c=relaxed/relaxed; "
    "d=example.com; s=s1; h=From:Received:Received:Subject; "
    "bh=47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=; b="
)
EXPECTED_STRICT_SIGNING_SHA = (
    "0b9bbb493ff38f88e17b8c94a55822dc799113cbb8720a607eff97a3682c95b1"
)
STRICT_RELAXED_BODY = " A \t  B   \r\nC \t\r\n\r\n"
STRICT_RELAXED_BODY_CANON = " A B\r\nC\r\n"
STRICT_RELAXED_BODY_HASH = "0/5QQmBUob36VzXA45BwX+B2fUoWnUOAQsfzMF3SFbo="


class BasicDKIMTests(unittest.TestCase):
    def test_parse_tag_list(self):
        r = parse_tag_list("v=1; a=rsa-sha256; d=example.com")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tags"]["d"], "example.com")

    def test_simple_non_empty_body(self):
        r = canon_body("hello\r\n\r\n", "simple")
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_body"], "hello\r\n")


class ParseTagListTests(unittest.TestCase):
    def test_basic_fixture_value(self):
        value = ("v=1; a=rsa-sha256; d=example.com; s=sel1; "
                 "h=from:to; bh=abc=; b=xyz=")
        r = parse_tag_list(value)
        self.assertTrue(r["ok"], r)
        self.assertIsNone(r["error_code"])
        self.assertEqual(r["tags"], {
            "v": "1",
            "a": "rsa-sha256",
            "d": "example.com",
            "s": "sel1",
            "h": "from:to",
            "bh": "abc=",   # padding '=' must survive the split
            "b": "xyz=",
        })

    def test_folds_between_tags_are_ignored(self):
        value = "v=1;\r\n a=rsa-sha256;\r\n d=example.com;\r\n s=s1"
        r = parse_tag_list(value)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tags"]["v"], "1")
        self.assertEqual(r["tags"]["a"], "rsa-sha256")
        self.assertEqual(r["tags"]["d"], "example.com")
        self.assertEqual(r["tags"]["s"], "s1")

    def test_fold_inside_colon_list_is_unfolded(self):
        r = parse_tag_list("v=1; h=From:\r\n To:Cc")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tags"]["h"], "From:To:Cc")

    def test_fold_inside_base64_value_rejoins(self):
        r = parse_tag_list("v=1; b=SIG\r\n\tDATA==")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tags"]["b"], "SIGDATA==")

    def test_tag_names_are_case_insensitive(self):
        r = parse_tag_list("V=1; A=RSA-SHA256; H=From")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["tags"]["v"], "1")
        self.assertEqual(r["tags"]["a"], "RSA-SHA256")  # value case untouched
        self.assertEqual(r["tags"]["h"], "From")

    def test_trailing_semicolon_tolerated(self):
        r = parse_tag_list("v=1; a=rsa-sha256;")
        self.assertTrue(r["ok"], r)
        self.assertEqual(set(r["tags"]), {"v", "a"})

    def test_duplicate_tag_detected(self):
        r = parse_tag_list("v=1; d=example.com; v=2")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "DUPLICATE_TAG")
        self.assertIsNone(r["tags"])

    def test_duplicate_tag_case_insensitive(self):
        r = parse_tag_list("H=From; h=To")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "DUPLICATE_TAG")

    def test_syntax_error_without_equals(self):
        r = parse_tag_list("v=1; this-is-not-a-tag; a=x")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "SYNTAX_ERROR")
        self.assertIsNone(r["tags"])

    def test_syntax_error_bad_tag_name(self):
        for bad in ("1v=1", "bad name=x", "=value", "v=1; 2bad=x"):
            r = parse_tag_list(bad)
            self.assertFalse(r["ok"], msg=bad)
            self.assertEqual(r["error_code"], "SYNTAX_ERROR", msg=bad)

    def test_non_string_value_is_syntax_error(self):
        r = parse_tag_list(None)  # type: ignore[arg-type]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "SYNTAX_ERROR")


class SimpleBodyCanonicalizationTests(unittest.TestCase):
    def test_empty_body(self):
        r = canon_body("", "simple")
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_body"], "")
        self.assertEqual(r["body_hash_b64"], EMPTY_SHA256_B64)

    def test_crlf_only_body_is_empty(self):
        # Fixture strict op 1: two empty lines -> canonical empty body.
        r = canon_body("\r\n\r\n", "simple")
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_body"], "")
        self.assertEqual(r["body_hash_b64"], EMPTY_SHA256_B64)

    def test_single_terminated_line_hash_anchor(self):
        r = canon_body("Hello world\r\n", "simple")
        self.assertEqual(r["canonical_body"], "Hello world\r\n")
        self.assertEqual(r["body_hash_b64"],
                         "yGIXoM91E1DiKjvCBcC8NlWyw54TdfMQ08sdtwtOO4I=")

    def test_trailing_blank_lines_collapsed_to_one_terminator(self):
        r = canon_body("hello\r\n\r\n", "simple")
        self.assertEqual(r["canonical_body"], "hello\r\n")
        r = canon_body("A\r\n\r\n\r\n", "simple")
        self.assertEqual(r["canonical_body"], "A\r\n")

    def test_inline_whitespace_and_interior_blank_lines_preserved(self):
        body = "A  B\tC\r\n\r\nX\r\n"
        r = canon_body(body, "simple")
        self.assertEqual(r["canonical_body"], body)

    def test_unknown_algo_is_error(self):
        r = canon_body("A\r\n", "bogus")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER")


class RelaxedBodyCanonicalizationTests(unittest.TestCase):
    def test_crlf_only_body_is_empty(self):
        # Fixture strict op 2: relaxed also drops all trailing empty lines.
        r = canon_body("\r\n\r\n", "relaxed")
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_body"], "")
        self.assertEqual(r["body_hash_b64"], EMPTY_SHA256_B64)

    def test_strict_fixture_inline_folding_and_blank_lines(self):
        # Fixture strict op 3: WSP runs collapse, line-end WSP trimmed and
        # the trailing empty line removed; the last content line keeps CRLF.
        r = canon_body(STRICT_RELAXED_BODY, "relaxed")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["canonical_body"], STRICT_RELAXED_BODY_CANON)
        self.assertEqual(r["body_hash_b64"], STRICT_RELAXED_BODY_HASH)

    def test_collapse_inline_wsp_and_trim_line_ends(self):
        r = canon_body("a   \t\r\nb\t \r\n", "relaxed")
        self.assertEqual(r["canonical_body"], "a\r\nb\r\n")
        self.assertEqual(r["body_hash_b64"],
                         sha256_b64("a\r\nb\r\n"))

    def test_leading_whitespace_collapsed_but_preserved(self):
        r = canon_body("   A\r\n", "relaxed")
        self.assertEqual(r["canonical_body"], " A\r\n")

    def test_trailing_whitespace_only_line_removed(self):
        r = canon_body("A\r\n   \t\r\n", "relaxed")
        self.assertEqual(r["canonical_body"], "A\r\n")

    def test_interior_blank_line_preserved(self):
        r = canon_body("A\r\n   \r\nB\r\n", "relaxed")
        self.assertEqual(r["canonical_body"], "A\r\n\r\nB\r\n")

    def test_unterminated_final_line_not_force_terminated(self):
        r = canon_body("A  B", "relaxed")
        self.assertEqual(r["canonical_body"], "A B")

    def test_simple_and_relaxed_differ_on_whitespace(self):
        body = "A  B \r\n"
        self.assertEqual(canon_body(body, "simple")["canonical_body"],
                         "A  B \r\n")
        self.assertEqual(canon_body(body, "relaxed")["canonical_body"],
                         "A B\r\n")


class BodyLengthTruncationTests(unittest.TestCase):
    def test_truncate_canonical_bytes(self):
        r = canon_body("Hello world\r\n", "simple", body_len=5)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["canonical_body"], "Hello")
        self.assertEqual(r["body_hash_b64"], sha256_b64("Hello"))

    def test_body_len_zero_hashes_empty(self):
        r = canon_body("abc\r\n", "simple", body_len=0)
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_body"], "")
        self.assertEqual(r["body_hash_b64"], EMPTY_SHA256_B64)

    def test_body_len_equal_canonical_length(self):
        canonical = "abc\r\n"  # 5 octets
        full = canon_body(canonical, "simple")
        limited = canon_body(canonical, "simple", body_len=5)
        self.assertTrue(limited["ok"])
        self.assertEqual(limited["body_hash_b64"], full["body_hash_b64"])

    def test_body_len_exceeding_canonical_length_errors(self):
        r = canon_body("abc\r\n", "simple", body_len=6)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BODY_LENGTH_EXCEEDED")
        self.assertIsNone(r["canonical_body"])
        self.assertIsNone(r["body_hash_b64"])

        r2 = canon_body("abc\r\n", "relaxed", body_len=100)
        self.assertEqual(r2["error_code"], "BODY_LENGTH_EXCEEDED")

    def test_truncation_is_octet_based(self):
        # relaxed canonical form "A B\r\n" is 5 bytes; cut after 2 bytes.
        r = canon_body("A  B\r\n", "relaxed", body_len=2)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["canonical_body"], "A ")
        self.assertEqual(r["body_hash_b64"], sha256_b64(b"A "))

    def test_bool_body_len_rejected(self):
        r = canon_body("abc\r\n", "simple", body_len=True)  # type: ignore[arg-type]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "SYNTAX_ERROR")


class SigningInputStrictFixtureTests(unittest.TestCase):
    def test_strict_fixture_build_matches_rfc_vector(self):
        r = build_signing_input(
            STRICT_HEADERS, STRICT_DKIM_VALUE, "\r\n\r\n"
        )
        self.assertTrue(r["ok"], r)
        self.assertIsNone(r["error_code"])
        self.assertEqual(r["header_algo"], "relaxed")
        self.assertEqual(r["body_algo"], "relaxed")
        self.assertEqual(r["body_hash_b64"], EMPTY_SHA256_B64)
        self.assertTrue(r["body_hash_match"])
        self.assertEqual(r["signing_input"], EXPECTED_STRICT_SIGNING_INPUT)
        self.assertEqual(r["signing_sha256_hex"],
                         EXPECTED_STRICT_SIGNING_SHA)

    def test_run_scenario_matches_checker_contract(self):
        ops = [
            {"op": "canon_body", "body": STRICT_RELAXED_BODY,
             "algo": "relaxed"},
            {"op": "build_signing_input", "headers": STRICT_HEADERS,
             "dkim_header_value": STRICT_DKIM_VALUE, "body": "\r\n\r\n"},
        ]
        results = run_scenario(ops)
        self.assertEqual(results[0]["canonical_body"],
                         STRICT_RELAXED_BODY_CANON)
        self.assertEqual(results[1]["signing_sha256_hex"],
                         EXPECTED_STRICT_SIGNING_SHA)


class HeaderSelectionAndCanonTests(unittest.TestCase):
    def test_duplicate_h_names_map_to_successive_occurrences(self):
        headers = [
            {"name": "Received", "value": " first"},
            {"name": "From", "value": " a@example.com"},
            {"name": "Received", "value": " second"},
        ]
        dkim = (" v=1; a=rsa-sha256; c=relaxed/relaxed; d=e.com; s=s; "
                "h=From:Received:Received; bh=%s; b=sig" % EMPTY_SHA256_B64)
        r = build_signing_input(headers, dkim, "\r\n\r\n")
        self.assertTrue(r["ok"], r)
        si = r["signing_input"]
        self.assertIn("from: a@example.com\r\n", si)
        self.assertIn("received: first\r\n", si)
        self.assertIn("received: second\r\n", si)
        # The two Received lines must be distinct and in h= order.
        self.assertLess(si.index("received: first"),
                        si.index("received: second"))
        self.assertLess(si.index("from:"), si.index("received: first"))

    def test_h_order_overrides_message_order(self):
        headers = [
            {"name": "Received", "value": " top"},
            {"name": "From", "value": " alice@example.com"},
        ]
        dkim = (" v=1; a=rsa-sha256; c=relaxed/simple; d=e.com; s=s; "
                "h=From:Received; bh=%s; b=sig" % EMPTY_SHA256_B64)
        r = build_signing_input(headers, dkim, "\r\n\r\n")
        self.assertTrue(r["ok"], r)
        si = r["signing_input"]
        self.assertLess(si.index("from: alice@example.com"),
                        si.index("received: top"))

    def test_missing_h_header_is_skipped_not_fatal(self):
        headers = [{"name": "From", "value": " a@example.com"}]
        dkim = (" v=1; a=rsa-sha256; c=simple/simple; d=e.com; s=s; "
                "h=From:Subject:NotThere; bh=%s; b=sig" % EMPTY_SHA256_B64)
        r = build_signing_input(headers, dkim, "\r\n\r\n")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["signing_input"].startswith(
            "From: a@example.com\r\nDKIM-Signature:"))

    def test_simple_header_canon_preserves_case_and_folds(self):
        headers = [
            {"name": "X-Custom", "value": " line1\r\n\tline2  "},
            {"name": "From", "value": " A <a@e.com>"},
        ]
        dkim = (" v=1; a=rsa-sha256; c=simple/simple; d=e.com; s=s; "
                "h=X-Custom:From; bh=%s; b=sig" % EMPTY_SHA256_B64)
        r = build_signing_input(headers, dkim, "\r\n\r\n")
        self.assertTrue(r["ok"], r)
        si = r["signing_input"]
        # simple: original name case, fold CRLF+TAB and trailing spaces kept.
        self.assertIn("X-Custom: line1\r\n\tline2  \r\n", si)
        self.assertIn("From: A <a@e.com>\r\n", si)
        # DKIM name keeps the supplied casing; the b= value is emptied and
        # the signing input terminates at the empty b= tag.
        self.assertIn("DKIM-Signature: v=1; a=rsa-sha256; c=simple/simple;", si)
        self.assertNotIn("b=sig", si)
        self.assertTrue(si.endswith("b="))

    def test_relaxed_unfolds_dkim_tag_list_and_lowercases_name(self):
        dkim = (" v=1; a=rsa-sha256; c=relaxed/relaxed; d=e.com; s=s1;\r\n"
                " h=From; bh=%s;\r\n b=SIG" % EMPTY_SHA256_B64)
        r = build_signing_input([{"name": "From", "value": " A <a@e.com>"}],
                                dkim, "\r\n\r\n")
        self.assertTrue(r["ok"], r)
        si = r["signing_input"]
        self.assertNotIn("\r\n", si.split("dkim-signature:", 1)[1])
        self.assertIn("dkim-signature: v=1; a=rsa-sha256; "
                      "c=relaxed/relaxed; d=e.com; s=s1; h=From; "
                      "bh=%s; b=" % EMPTY_SHA256_B64, si)

    def test_custom_dkim_header_name(self):
        dkim = (" v=1; a=ed25519-sha256; d=e.com; s=s; h=From; "
                "bh=%s; b=sig" % EMPTY_SHA256_B64)
        r = build_signing_input(
            [{"name": "From", "value": " a@e.com"}], dkim, "\r\n\r\n",
            dkim_header_name="X-DKIM-Signature",
        )
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["header_algo"], "simple")  # c omitted -> simple
        self.assertIn("\r\nX-DKIM-Signature: v=1; a=ed25519-sha256;",
                      r["signing_input"])
        self.assertTrue(r["signing_input"].endswith("b="))


class BSurgeryTests(unittest.TestCase):
    def test_b_value_removal_does_not_damage_other_tags(self):
        # The signature token "abc" also occurs inside d=abc.example.com;
        # naive str.replace would corrupt the d= tag.
        dkim = (" v=1; a=rsa-sha256; c=simple/simple; d=abc.example.com; "
                "s=s1; h=From; bh=%s; b=abc" % EMPTY_SHA256_B64)
        r = build_signing_input(
            [{"name": "From", "value": " a@abc.example.com"}],
            dkim, "\r\n\r\n",
        )
        self.assertTrue(r["ok"], r)
        si = r["signing_input"]
        self.assertIn("d=abc.example.com", si)
        self.assertNotIn("d=.example.com", si)
        self.assertTrue(si.rstrip().endswith("b="))
        self.assertNotIn("b=abc", si)

    def test_b_tag_in_middle_is_emptied_with_boundaries_intact(self):
        dkim = (" v=1; b=SECRETSIG; a=rsa-sha256; c=simple/simple; "
                "d=example.com; s=s1; h=From; bh=%s" % EMPTY_SHA256_B64)
        r = build_signing_input(
            [{"name": "From", "value": " a@example.com"}],
            dkim, "\r\n\r\n",
        )
        self.assertTrue(r["ok"], r)
        si = r["signing_input"]
        self.assertNotIn("SECRETSIG", si)
        self.assertIn("v=1; b=; a=rsa-sha256;", si)
        self.assertIn("d=example.com", si)
        self.assertTrue(r["body_hash_match"])


class DKIMHeaderValidationTests(unittest.TestCase):
    def _build(self, dkim_value, body="\r\n\r\n", headers=None):
        if headers is None:
            headers = [{"name": "From", "value": " a@e.com"}]
        return build_signing_input(headers, dkim_value, body)

    def test_missing_required_tag(self):
        # No bh= and no b= / d= ... exercise the required-tag path.
        dkim = " v=1; a=rsa-sha256; d=e.com; s=s; h=From; b=x"
        r = self._build(dkim)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER")
        self.assertIsNone(r["signing_input"])

        dkim_no_d = (" v=1; a=rsa-sha256; s=s; h=From; "
                     "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim_no_d)
        self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER")

    def test_bad_version(self):
        dkim = (" v=2; a=rsa-sha256; d=e.com; s=s; h=From; "
                "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim)
        self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER")

    def test_unsupported_algorithm(self):
        dkim = (" v=1; a=rsa-sha1; d=e.com; s=s; h=From; "
                "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim)
        self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER")

    def test_ed25519_algorithm_accepted(self):
        dkim = (" v=1; a=ed25519-sha256; d=e.com; s=s; h=From; "
                "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim)
        self.assertTrue(r["ok"], r)

    def test_bad_c_algorithm(self):
        for c in ("c=foo/bar", "c=relaxed/weird", "c=simple"):
            # "c=simple" is valid (header simple, body defaults simple);
            # only the malformed values below must fail.
            if c == "c=simple":
                continue
            dkim = (" v=1; a=rsa-sha256; %s; d=e.com; s=s; h=From; "
                    "bh=%s; b=x" % (c, EMPTY_SHA256_B64))
            r = self._build(dkim)
            self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER", msg=c)

    def test_c_defaults_to_simple_simple(self):
        dkim = (" v=1; a=rsa-sha256; d=e.com; s=s; h=From; "
                "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim)
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["header_algo"], r["body_algo"]),
                         ("simple", "simple"))

    def test_c_single_algo_defaults_body_to_simple(self):
        dkim = (" v=1; a=rsa-sha256; c=relaxed; d=e.com; s=s; h=From; "
                "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim, body="Hello\r\n")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["header_algo"], r["body_algo"]),
                         ("relaxed", "simple"))

    def test_duplicate_tag_propagates_duplicate_code(self):
        dkim = (" v=1; v=1; a=rsa-sha256; d=e.com; s=s; h=From; "
                "bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "DUPLICATE_TAG")

    def test_syntax_error_propagates(self):
        r = self._build("v=1; no-equals-sign; a=x")
        self.assertEqual(r["error_code"], "SYNTAX_ERROR")

    def test_l_overflow_reported(self):
        dkim = (" v=1; a=rsa-sha256; c=simple/simple; d=e.com; s=s; "
                "h=From; l=999; bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim, body="abc\r\n")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BODY_LENGTH_EXCEEDED")

    def test_l_truncation_wired_to_body_hash(self):
        body = "abcdef\r\n"          # canonical simple: 8 octets
        claimed = sha256_b64(b"abc")  # l=3 truncates canonical bytes
        dkim = (" v=1; a=rsa-sha256; c=simple/simple; d=e.com; s=s; "
                "h=From; l=3; bh=%s; b=x" % claimed)
        r = self._build(dkim, body=body)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["body_hash_b64"], claimed)
        self.assertTrue(r["body_hash_match"])

    def test_malformed_l_rejected(self):
        dkim = (" v=1; a=rsa-sha256; d=e.com; s=s; h=From; "
                "l=abc; bh=%s; b=x" % EMPTY_SHA256_B64)
        r = self._build(dkim)
        self.assertEqual(r["error_code"], "INVALID_DKIM_HEADER")


class CliContractTests(unittest.TestCase):
    def test_no_arguments_exits_2(self):
        old_stdout = sys.stdout
        sys.stdout = open(os.devnull, "w")
        try:
            rc = dkimcanon_check.main([])
        finally:
            sys.stdout.close()
            sys.stdout = old_stdout
        self.assertEqual(rc, 2)

    def test_both_fixtures_via_subprocess(self):
        script = ROOT / "dkimcanon_check.py"
        basic = ROOT / "fixtures" / "basic_dkimcanon.json"
        strict = ROOT / "fixtures" / "strict_dkimcanon.json"
        proc = subprocess.run(
            [sys.executable, "-B", str(script), str(basic), str(strict)],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_dkimcanon", "strict_dkimcanon"])
        for report in reports:
            self.assertTrue(report["valid"], msg=report)
            self.assertIsNone(report["error"])
        strict_report = reports[1]
        build = strict_report["results"][3]
        self.assertTrue(build["ok"])
        self.assertTrue(build["body_hash_match"])
        self.assertEqual(build["signing_sha256_hex"],
                         EXPECTED_STRICT_SIGNING_SHA)
        basic_report = reports[0]
        self.assertEqual(basic_report["results"][1]["body_hash_b64"],
                         "yGIXoM91E1DiKjvCBcC8NlWyw54TdfMQ08sdtwtOO4I=")

    def test_invalid_schema_report_and_exit_1(self):
        bad = Path(tempfile.mkdtemp()) / "bad.json"
        bad.write_text(json.dumps({"name": "bad", "operations": []}),
                       encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "dkimcanon_check.py"),
             str(bad)],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertFalse(reports[0]["valid"])
        self.assertTrue(reports[0]["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
