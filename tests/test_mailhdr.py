"""Unit tests for the RFC 5322 / RFC 2047 mailhdr engine."""
import base64
import json
import unittest
from pathlib import Path

from mailhdr import (
    MailHeaderError,
    decode_encoded_words,
    evaluate_case,
    parse_addresses,
    route_message,
    unfold_headers,
)

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


class BasicMailHdrTest(unittest.TestCase):
    def test_basic_unfold_and_decode(self):
        report = evaluate_case(_load("basic_mailhdr.json"))
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertTrue(r[0]["ok"])
        self.assertEqual(r[0]["headers"][0]["value"], "Release Notice v2")
        self.assertTrue(r[1]["ok"])
        self.assertEqual(r[1]["text"], "Hello World")

    def test_basic_address_and_route(self):
        report = evaluate_case(_load("basic_mailhdr.json"))
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertTrue(r2["ok"])
        self.assertEqual(len(r2["mailboxes"]), 2)
        self.assertEqual(r2["mailboxes"][0]["address"], "alice@ops.example")
        r3 = report["results"][3]
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["targets"]["ops-queue"], ["alice@ops.example"])


class UnfoldHeadersTest(unittest.TestCase):
    def test_folding_preserves_wsp_and_strips_only_crlf(self):
        raw = "Subject: alpha\r\n   beta\r\n\tgamma\r\nX-Env: prod\r\n"
        headers = unfold_headers(raw)
        self.assertEqual(
            headers,
            [
                {"name": "Subject", "value": "alpha   beta\tgamma"},
                {"name": "X-Env", "value": "prod"},
            ],
        )

    def test_leading_and_trailing_wsp_of_body_is_stripped(self):
        headers = unfold_headers("X: \t  hello  \t \r\n")
        self.assertEqual(headers, [{"name": "X", "value": "hello"}])

    def test_bare_lf_rejected(self):
        with self.assertRaises(MailHeaderError):
            unfold_headers("Subject: bare-lf\n next\r\n")

    def test_bare_cr_rejected(self):
        with self.assertRaises(MailHeaderError):
            unfold_headers("Subject: bare-cr\r next\n")

    def test_non_ascii_and_control_bytes_rejected(self):
        with self.assertRaises(MailHeaderError):
            unfold_headers("Subject: café\r\n")
        with self.assertRaises(MailHeaderError):
            unfold_headers("Subject: bell\x07\r\n")

    def test_processing_stops_at_first_empty_line(self):
        raw = "A: 1\r\nB: 2\r\n\r\nBody: ignored\r\n"
        headers = unfold_headers(raw)
        self.assertEqual([h["name"] for h in headers], ["A", "B"])

    def test_continuation_before_any_field_rejected(self):
        with self.assertRaises(MailHeaderError):
            unfold_headers(" orphan\r\nSubject: x\r\n")

    def test_missing_colon_and_bad_field_name_rejected(self):
        with self.assertRaises(MailHeaderError):
            unfold_headers("NoColonHere\r\n")
        with self.assertRaises(MailHeaderError):
            unfold_headers("Bad Name: x\r\n")
        with self.assertRaises(MailHeaderError):
            unfold_headers(": x\r\n")

    def test_empty_input_returns_empty_list(self):
        self.assertEqual(unfold_headers(""), [])
        self.assertEqual(unfold_headers("\r\n\r\n"), [])


class EncodedWordsTest(unittest.TestCase):
    def test_q_encoding_underscore_and_hex_escapes(self):
        res = decode_encoded_words("=?ISO-8859-1?Q?caf=E9?=")
        self.assertEqual(res["text"], "café")
        self.assertEqual(res["invalid_words"], [])

    def test_base64_canonical_word_decodes(self):
        res = decode_encoded_words("=?utf-8?B?SGVsbG8=?=")
        self.assertEqual(res["text"], "Hello")

    def test_base64_bad_length_rejected(self):
        res = decode_encoded_words("=?utf-8?B?SGVsbG8?=")
        self.assertEqual(
            res["invalid_words"], ["=?utf-8?B?SGVsbG8?="]
        )
        self.assertEqual(res["text"], "=?utf-8?B?SGVsbG8?=")

    def test_base64_non_canonical_padding_bits_rejected(self):
        # QR== decodes to 'A' only if padding bits are ignored; strict
        # canonical Base64 must reject the non-zero residual bits.
        res = decode_encoded_words("ok =?utf-8?B?QR==?= end")
        self.assertEqual(res["invalid_words"], ["=?utf-8?B?QR==?="])
        self.assertEqual(res["text"], "ok =?utf-8?B?QR==?= end")
        with self.assertRaises(MailHeaderError):
            decode_encoded_words("=?utf-8?B?QR==?=", strict_words=True)

    def test_q_encoding_lone_equals_and_non_hex_rejected(self):
        res = decode_encoded_words("=?utf-8?Q?a=b?=")
        self.assertEqual(res["invalid_words"], ["=?utf-8?Q?a=b?="])
        res = decode_encoded_words("=?utf-8?Q?bad=ZZ?=")
        self.assertEqual(res["invalid_words"], ["=?utf-8?Q?bad=ZZ?="])

    def test_adjacent_words_drop_lws_and_rejoin_split_multibyte(self):
        # '告警通知' split across a Q word and a B word, broken inside a
        # multi-byte sequence, with mixed LWS between the words.
        text = (
            "=?UTF-8?q?=E5=91=8A=E8=AD?= \t "
            "=?utf-8?b?pumAmuefpQ==?="
        )
        res = decode_encoded_words(text)
        self.assertEqual(res["text"], "告警通知")
        self.assertEqual(res["invalid_words"], [])

    def test_whitespace_between_word_and_plain_text_preserved(self):
        res = decode_encoded_words("Keep  =?ISO-8859-1?q?caf=E9?=   tail")
        self.assertEqual(res["text"], "Keep  café   tail")

    def test_embedded_and_concatenated_words_without_lws_are_invalid(self):
        res = decode_encoded_words("foo=?utf-8?Q?bar?=")
        self.assertEqual(
            res["invalid_words"], ["=?utf-8?Q?bar?="]
        )
        res = decode_encoded_words(
            "=?utf-8?Q?a?==?utf-8?Q?b?="
        )
        self.assertEqual(
            res["invalid_words"],
            ["=?utf-8?Q?a?=", "=?utf-8?Q?b?="],
        )

    def test_strict_mode_fails_on_invalid_word(self):
        with self.assertRaises(MailHeaderError):
            decode_encoded_words(
                "ok =?utf-8?B?QR==?=", strict_words=True
            )

    def test_combined_failure_falls_back_to_per_word_decoding(self):
        # 0xFF is not valid UTF-8 in any context; the run cannot be
        # decoded as a whole, so the engine falls back word by word:
        # the undecodable word is reported invalid and kept verbatim
        # while the neighbour still decodes, with the LWS preserved.
        word1 = "=?utf-8?B?//8=?="          # b'\xff', undecodable
        word2 = "=?utf-8?B?YQ==?="          # b'a'
        res = decode_encoded_words(word1 + " " + word2)
        self.assertEqual(res["text"], "=?utf-8?B?//8=?= a")
        self.assertEqual(res["invalid_words"], ["=?utf-8?B?//8=?="])

    def test_unsupported_charset_and_encoding_rejected(self):
        res = decode_encoded_words("=?utf-10?Q?a?=")
        self.assertEqual(res["invalid_words"], ["=?utf-10?Q?a?="])
        res = decode_encoded_words("=?utf-8?Z?a?=")
        self.assertEqual(res["invalid_words"], ["=?utf-8?Z?a?="])

    def test_gb18030_charset(self):
        payload = "=?gb18030?B?" + base64.b64encode("中文".encode("gb18030")).decode("ascii") + "?="
        self.assertEqual(decode_encoded_words(payload)["text"], "中文")

    def test_empty_payload_rejected(self):
        res = decode_encoded_words("=?utf-8?B??=")
        self.assertEqual(res["invalid_words"], ["=?utf-8?B??="])


class ParseAddressesTest(unittest.TestCase):
    def test_nested_comments_with_escapes_are_stripped(self):
        value = "Bob (team (lead \\(ok\\))) <bob@team.example>"
        mbs = parse_addresses(value)["mailboxes"]
        self.assertEqual(len(mbs), 1)
        self.assertEqual(mbs[0]["display_name"], "Bob")
        self.assertEqual(mbs[0]["address"], "bob@team.example")

    def test_quoted_local_part_keeps_comma_and_at_literal(self):
        parsed = parse_addresses('"ops, oncall@v2"@EXAMPLE.COM')
        mb = parsed["mailboxes"][0]
        self.assertEqual(mb["address"], '"ops, oncall@v2"@example.com')
        self.assertEqual(mb["local_part"], "ops, oncall@v2")
        self.assertEqual(mb["domain"], "example.com")

    def test_quoted_local_part_with_escaped_quote(self):
        parsed = parse_addresses(r'"a\"b"@example.com')
        mb = parsed["mailboxes"][0]
        self.assertEqual(mb["local_part"], 'a"b')
        self.assertEqual(mb["address"], r'"a\"b"@example.com')

    def test_group_with_members_and_empty_groups(self):
        value = (
            "=?utf-8?b?5YC854+t57uE?=: "
            '"ops, oncall@v2"@example.com, bob@ops.example;, '
            "undisclosed: (none);, empty:;"
        )
        parsed = parse_addresses(value)
        self.assertEqual(len(parsed["mailboxes"]), 2)
        self.assertTrue(all(mb["group"] == "值班组" for mb in parsed["mailboxes"]))
        self.assertEqual(
            parsed["groups"],
            [
                {
                    "name": "值班组",
                    "addresses": [
                        '"ops, oncall@v2"@example.com',
                        "bob@ops.example",
                    ],
                },
                {"name": "undisclosed", "addresses": []},
                {"name": "empty", "addresses": []},
            ],
        )

    def test_unclosed_comment_quote_and_angle_rejected(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses("Alice (outer (unclosed) <a@example.com>")
        with self.assertRaises(MailHeaderError):
            parse_addresses('"unclosed_local@example.com')
        with self.assertRaises(MailHeaderError):
            parse_addresses("Alice <alice@example.com")

    def test_unmatched_close_paren_rejected(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses("bob@example.com)")

    def test_angle_addr_edge_cases_rejected(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses("Alice <>")
        with self.assertRaises(MailHeaderError):
            parse_addresses("Alice <<a@example.com>>")
        with self.assertRaises(MailHeaderError):
            parse_addresses("Alice <a@example.com> extra")

    def test_dot_atom_local_part_rules(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses(".bad@example.com")
        with self.assertRaises(MailHeaderError):
            parse_addresses("bad.@example.com")
        with self.assertRaises(MailHeaderError):
            parse_addresses("a..b@example.com")
        mb = parse_addresses("a.b.c@example.com")["mailboxes"][0]
        self.assertEqual(mb["local_part"], "a.b.c")

    def test_domain_labels_and_domain_literal(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses("a@-bad.example")
        with self.assertRaises(MailHeaderError):
            parse_addresses("a@bad-.example")
        with self.assertRaises(MailHeaderError):
            parse_addresses("a@example.")
        mb = parse_addresses("a@[192.0.2.1]")["mailboxes"][0]
        self.assertEqual(mb["domain"], "[192.0.2.1]")
        self.assertEqual(mb["address"], "a@[192.0.2.1]")

    def test_display_name_decodes_encoded_words_and_drops_inner_lws(self):
        value = (
            "=?utf-8?B?5p2O?=  =?utf-8?B?5p2w6YeM5pav?= <x@example.com>"
        )
        mb = parse_addresses(value)["mailboxes"][0]
        self.assertEqual(mb["display_name"], "李杰里斯")

    def test_encoded_words_inside_quotes_or_addr_spec_are_literal(self):
        mb = parse_addresses(
            '"=?utf-8?B?5YWz?=" <a@example.com>'
        )["mailboxes"][0]
        self.assertEqual(mb["display_name"], "=?utf-8?B?5YWz?=")
        mb = parse_addresses("=?utf-8?B?YQ==?=@example.com")["mailboxes"][0]
        self.assertEqual(mb["local_part"], "=?utf-8?B?YQ==?=")

    def test_stray_semicolon_unclosed_and_nested_groups_rejected(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses("a@example.com;")
        with self.assertRaises(MailHeaderError):
            parse_addresses("team: a@example.com")
        with self.assertRaises(MailHeaderError):
            parse_addresses("outer: inner: b@example.com;;")

    def test_empty_comma_elements_rejected(self):
        with self.assertRaises(MailHeaderError):
            parse_addresses("a@example.com,")
        with self.assertRaises(MailHeaderError):
            parse_addresses(",a@example.com")

    def test_empty_and_comment_only_values(self):
        self.assertEqual(
            parse_addresses(""), {"mailboxes": [], "groups": []}
        )
        self.assertEqual(
            parse_addresses("(only a comment)"),
            {"mailboxes": [], "groups": []},
        )

    def test_comments_inside_dot_atom_and_after_domain(self):
        mb = parse_addresses("a(b)c@example.com")["mailboxes"][0]
        # The comment separates two dot-atom tokens; the logical
        # local-part keeps the dot-atom join.
        self.assertEqual(mb["local_part"], "a.c")
        self.assertEqual(mb["address"], "a.c@example.com")
        mb = parse_addresses("a@b.com(no space)")["mailboxes"][0]
        self.assertEqual(mb["domain"], "b.com")

    def test_raw_b64_unfold_and_route_path(self):
        raw = "Subject: hi\r\nTo: z@x.example\r\n"
        report = evaluate_case(
            {
                "operations": [
                    {
                        "op": "route",
                        "raw_b64": base64.b64encode(
                            raw.encode("latin-1")
                        ).decode("ascii"),
                        "routes": [
                            {"domain": "x.example", "target": "q"}
                        ],
                    }
                ]
            }
        )
        self.assertTrue(report["valid"])
        result = report["results"][0]
        self.assertTrue(result["ok"])
        self.assertEqual(result["subject"], "hi")
        self.assertEqual(result["targets"], {"q": ["z@x.example"]})


class RouteMessageTest(unittest.TestCase):
    def test_routing_group_domain_default_and_dedup(self):
        raw = (
            "Subject: =?utf-8?B?5qC45b+D5ZGK6K2m?=\r\n"
            "To: =?utf-8?b?5YC854+t57uE?=: "
            '"ops, oncall@v2"@example.com,\r\n'
            "  bob@ops.example;, empty:;\r\n"
            "Cc: bob@ops.example, fallback@other.example\r\n"
        )
        routes = [
            {"group": "值班组", "target": "oncall-pager"},
            {"domain": "other.example", "target": "archive"},
        ]
        res = route_message(raw, routes, default_target="default-q")
        self.assertEqual(res["subject"], "核心告警")
        self.assertEqual(
            [r["address"] for r in res["recipients"]],
            [
                '"ops, oncall@v2"@example.com',
                "bob@ops.example",
                "fallback@other.example",
            ],
        )
        self.assertEqual(
            [r["target"] for r in res["recipients"]],
            ["oncall-pager", "oncall-pager", "archive"],
        )
        self.assertEqual(
            res["targets"],
            {
                "oncall-pager": [
                    '"ops, oncall@v2"@example.com',
                    "bob@ops.example",
                ],
                "archive": ["fallback@other.example"],
            },
        )
        self.assertEqual(len(res["groups"]), 2)


class SchemaValidationTest(unittest.TestCase):
    def _report(self, case):
        return evaluate_case(case)

    def test_bad_outer_schema(self):
        self.assertFalse(self._report({"operations": []})["valid"])
        self.assertFalse(self._report({})["valid"])
        self.assertFalse(self._report("nope")["valid"])
        report = self._report(
            {"name": "x", "operations": [{"op": "frobnicate"}]}
        )
        self.assertFalse(report["valid"])

    def test_unfold_raw_contract(self):
        good = self._report(
            {"operations": [{"op": "unfold", "raw": "A: b\r\n"}]}
        )
        self.assertTrue(good["valid"])
        self.assertTrue(good["results"][0]["ok"])
        both = self._report(
            {
                "operations": [
                    {"op": "unfold", "raw": "A: b\r\n", "raw_b64": "QQ=="}
                ]
            }
        )
        self.assertFalse(both["valid"])
        bad_b64 = self._report(
            {"operations": [{"op": "unfold", "raw_b64": "@@@"}]}
        )
        self.assertFalse(bad_b64["valid"])
        missing = self._report({"operations": [{"op": "unfold"}]})
        self.assertFalse(missing["valid"])

    def test_strict_words_type_checked(self):
        report = self._report(
            {
                "operations": [
                    {"op": "decode_words", "text": "a", "strict_words": "yes"}
                ]
            }
        )
        self.assertFalse(report["valid"])

    def test_route_schema_checked(self):
        report = self._report(
            {
                "operations": [
                    {
                        "op": "route",
                        "raw": "To: a@example.com\r\n",
                        "routes": [{"target": 7}],
                    }
                ]
            }
        )
        self.assertFalse(report["valid"])

    def test_protocol_failure_is_ok_false_not_invalid_case(self):
        report = self._report(
            {"operations": [{"op": "unfold", "raw": "Subject: x\n y\n"}]}
        )
        self.assertTrue(report["valid"])
        self.assertFalse(report["results"][0]["ok"])


class StrictFixtureContractTest(unittest.TestCase):
    def test_strict_fixture_end_to_end(self):
        report = evaluate_case(_load("strict_mailhdr.json"))
        self.assertTrue(report["valid"])
        results = report["results"]

        self.assertTrue(results[0]["ok"])
        self.assertEqual(
            results[0]["headers"][0]["value"], "alpha   beta\tgamma"
        )
        self.assertFalse(results[1]["ok"])

        self.assertEqual(results[2]["text"], "告警通知")
        self.assertEqual(results[3]["text"], "Keep  café   tail")

        self.assertTrue(results[4]["ok"])
        self.assertEqual(
            results[4]["invalid_words"],
            ["=?utf-8?B?QR==?=", "=?utf-8?Q?bad=ZZ?="],
        )
        self.assertEqual(
            results[4]["text"],
            "ok =?utf-8?B?QR==?= =?utf-8?Q?bad=ZZ?= end",
        )
        self.assertFalse(results[5]["ok"])
        self.assertIn("strict", results[5]["error"])

        parsed = results[6]
        self.assertTrue(parsed["ok"])
        self.assertEqual(len(parsed["mailboxes"]), 2)
        self.assertEqual(parsed["groups"][1]["name"], "undisclosed")
        self.assertEqual(parsed["groups"][1]["addresses"], [])
        for idx in (7, 8, 9):
            self.assertFalse(results[idx]["ok"], idx)

        routed = results[10]
        self.assertTrue(routed["ok"])
        self.assertEqual(routed["subject"], "核心告警")
        self.assertEqual(
            list(routed["targets"]), ["oncall-pager", "archive"]
        )


if __name__ == "__main__":
    unittest.main()
