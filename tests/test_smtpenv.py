"""Boundary and regression tests for the smtpenv RFC 5321 implementation."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

# Allow ``import smtpenv`` / ``import smtp_check`` regardless of the runner
# (unittest discovery from the repo root or pytest launched from anywhere).
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import smtp_check  # noqa: E402
from smtpenv import SmtpSchemaError, evaluate_case, parse_path, run_session  # noqa: E402

FIXTURES = ROOT / "fixtures"


def codes(result):
    return [reply["code"] for reply in result["replies"]]


def run(lines, config=None):
    return run_session(lines, config)


class BasicSmtpTest(unittest.TestCase):
    def test_simple_path(self):
        r = parse_path("<alice@Example.COM>", "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["normalized"], "alice@example.com")
        self.assertEqual(r["local_part"], "alice")
        self.assertEqual(r["domain"], "example.com")

    def test_simple_session(self):
        res = run([
            "EHLO client.test",
            "MAIL FROM:<alice@example.com>",
            "RCPT TO:<bob@example.com>",
            "DATA",
            "Hello",
            ".",
            "QUIT",
        ])
        self.assertEqual(res["final_state"], "CLOSED")
        self.assertEqual(codes(res), [250, 250, 250, 354, 250, 221])
        self.assertEqual(len(res["transactions"]), 1)
        txn = res["transactions"][0]
        self.assertEqual(txn["body"], "Hello")
        self.assertEqual(txn["bytes"], 7)
        self.assertEqual(txn["mail_from"], "alice@example.com")
        self.assertEqual(txn["rcpt_to"], ["bob@example.com"])
        self.assertEqual(txn["esmtp_params"], {})


class ParsePathEnvelopeTest(unittest.TestCase):
    def test_brackets_are_mandatory(self):
        for raw in ("alice@example.com", "<alice@example.com",
                    "alice@example.com>", "<a@b.com>trailing"):
            with self.subTest(raw=raw):
                r = parse_path(raw, "mail_from")
                self.assertFalse(r["ok"])
                self.assertIsNotNone(r["error"])
                self.assertIsNone(r["normalized"])

    def test_outer_whitespace_is_tolerated(self):
        r = parse_path("   <alice@example.com>  \n", "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["normalized"], "alice@example.com")

    def test_missing_at_and_empty_parts(self):
        self.assertFalse(parse_path("<no-at-sign>", "mail_from")["ok"])
        self.assertFalse(parse_path("<@example.com>", "mail_from")["ok"])
        self.assertFalse(parse_path("<alice@>", "mail_from")["ok"])
        self.assertFalse(parse_path("<@>", "mail_from")["ok"])

    def test_empty_reverse_path_only_for_mail_from(self):
        mf = parse_path("<>", "mail_from")
        self.assertTrue(mf["ok"])
        self.assertEqual(mf["normalized"], "")
        self.assertEqual(mf["local_part"], "")
        self.assertEqual(mf["domain"], "")
        rcpt = parse_path("<>", "rcpt_to")
        self.assertFalse(rcpt["ok"])

    def test_domainless_postmaster_only_for_rcpt(self):
        for raw in ("<PostMaster>", "<POSTMASTER>", "<postmaster>"):
            with self.subTest(raw=raw):
                r = parse_path(raw, "rcpt_to")
                self.assertTrue(r["ok"])
                self.assertEqual(r["normalized"], "postmaster")
                self.assertEqual(r["local_part"], "postmaster")
                self.assertEqual(r["domain"], "")
        self.assertFalse(parse_path("<postmaster>", "mail_from")["ok"])

    def test_local_case_preserved_domain_lowercased(self):
        r = parse_path("<Alice.Bob@Example.COM>", "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["local_part"], "Alice.Bob")
        self.assertEqual(r["domain"], "example.com")
        self.assertEqual(r["normalized"], "Alice.Bob@example.com")


class ParsePathLocalPartTest(unittest.TestCase):
    def test_dot_atom_segments(self):
        self.assertTrue(parse_path("<a.b.c@example.com>", "mail_from")["ok"])
        self.assertTrue(parse_path("<user_name@example.com>", "mail_from")["ok"])
        self.assertTrue(
            parse_path("<a!#$%&'*+/=?^_`{|}~-@example.com>", "mail_from")["ok"]
        )
        for bad in ("<.a@example.com>", "<a.@example.com>",
                    "<a..b@example.com>", "<.@example.com>"):
            with self.subTest(bad=bad):
                self.assertFalse(parse_path(bad, "mail_from")["ok"])

    def test_local_part_64_byte_boundary(self):
        ok = parse_path("<" + "a" * 64 + "@example.com>", "mail_from")
        self.assertTrue(ok["ok"])
        self.assertEqual(len(ok["local_part"]), 64)
        too_long = parse_path("<" + "a" * 65 + "@example.com>", "mail_from")
        self.assertFalse(too_long["ok"])

    def test_quoted_string_with_space_and_escapes(self):
        r = parse_path(r'<"ops lead"@example.com>', "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["local_part"], '"ops lead"')
        self.assertEqual(r["normalized"], '"ops lead"@example.com')

        r2 = parse_path(r'<"ops \"lead\""@example.com>', "mail_from")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["local_part"], r'"ops \"lead\""')
        self.assertEqual(r2["normalized"], r'"ops \"lead\""@example.com')

        r3 = parse_path(r'<"a\\b"@example.com>', "mail_from")
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["local_part"], r'"a\\b"')

    def test_quoted_string_rejects_bad_content(self):
        for bad in (
            r'<"unterminated@example.com>',      # no closing quote
            r'<"dangling\"@example.com>',       # escape consumes closing quote
            r'<"dangling\>@example.com>',        # escaped '>' then no close
            '<"non-ascii-é"@example.com>',  # non-printable-ASCII inside
        ):
            with self.subTest(bad=bad):
                self.assertFalse(parse_path(bad, "mail_from")["ok"])

    def test_fixture_quoted_local_with_ipv6_literal(self):
        raw = r'<"ops \"lead\""@[IPv6:2001:0db8::0001]>'
        r = parse_path(raw, "mail_from")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["local_part"], r'"ops \"lead\""')
        self.assertEqual(r["domain"], "[IPv6:2001:db8::1]")
        self.assertEqual(
            r["normalized"], r'"ops \"lead\""@[IPv6:2001:db8::1]'
        )


class ParsePathDomainLiteralTest(unittest.TestCase):
    def test_dns_domain_rules(self):
        self.assertEqual(
            parse_path("<u@EXAMPLE.COM>", "mail_from")["domain"], "example.com"
        )
        self.assertTrue(parse_path("<u@" + "a" * 63 + ".com>", "mail_from")["ok"])
        self.assertFalse(
            parse_path("<u@" + "a" * 64 + ".com>", "mail_from")["ok"]
        )
        # Total length 253 is allowed, 254 is rejected.
        d253 = "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 61
        self.assertEqual(len(d253), 253)
        self.assertTrue(parse_path("<u@" + d253 + ">", "mail_from")["ok"])
        d254 = "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 62
        self.assertEqual(len(d254), 254)
        self.assertFalse(parse_path("<u@" + d254 + ">", "mail_from")["ok"])
        for bad_domain in ("-bad.com", "bad-.com", "bad..com", ".bad.com",
                           "bad_domain.com", "bad .com"):
            with self.subTest(bad_domain=bad_domain):
                self.assertFalse(
                    parse_path("<u@" + bad_domain + ">", "mail_from")["ok"]
                )

    def test_strict_ipv4_literal(self):
        r = parse_path("<u@[192.0.2.1]>", "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["domain"], "[192.0.2.1]")
        for bad in ("[0192.0.2.1]", "[256.1.1.1]", "[1.2.3]", "[1.2.3.4.5]",
                    "[1.02.3.4]"):
            with self.subTest(bad=bad):
                self.assertFalse(parse_path("<u@" + bad + ">", "mail_from")["ok"])

    def test_ipv6_literal_canonicalization(self):
        r = parse_path("<u@[IPv6:2001:0db8::0001]>", "mail_from")
        self.assertTrue(r["ok"])
        self.assertEqual(r["domain"], "[IPv6:2001:db8::1]")
        self.assertEqual(r["normalized"], "u@[IPv6:2001:db8::1]")

        r2 = parse_path("<u@[ipv6:FE80::0001]>", "mail_from")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["domain"], "[IPv6:fe80::1]")

        r3 = parse_path("<u@[IPv6:::1]>", "mail_from")
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["domain"], "[IPv6:::1]")

        for bad in ("[IPv6:gg::1]", "[IPv6:2001:db8::1:2:3:4:5:6:7:8]",
                    "[IPv4:1.2.3.4]", "[IPv6:2001:db8::%eth0]"):
            with self.subTest(bad=bad):
                self.assertFalse(parse_path("<u@" + bad + ">", "mail_from")["ok"])


class ParsePathSourceRouteTest(unittest.TestCase):
    def test_single_hop_route_stripped(self):
        r = parse_path("<@hop1.test:second@example.com>", "rcpt_to")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["normalized"], "second@example.com")
        self.assertEqual(r["local_part"], "second")
        self.assertEqual(r["domain"], "example.com")

    def test_multi_hop_route(self):
        r = parse_path("<@h1.test,@h2.example:user@d.com>", "mail_from")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["normalized"], "user@d.com")

    def test_invalid_routes_rejected(self):
        for bad in (
            "<@bad_domain:user@d.com>",   # hop is not a valid DNS domain
            "<@hop1.test>",               # missing ':' terminator
            "<@hop1.test:>",              # empty mailbox
            "<hop1.test:user@d.com>",     # route prefix missing '@'
            "<@:user@d.com>",             # empty hop
        ):
            with self.subTest(bad=bad):
                self.assertFalse(parse_path(bad, "mail_from")["ok"])


class ParsePathSchemaTest(unittest.TestCase):
    def test_type_and_role_errors_raise(self):
        with self.assertRaises(SmtpSchemaError):
            parse_path(123)  # type: ignore[arg-type]
        with self.assertRaises(SmtpSchemaError):
            parse_path("<a@b.com>", role="cc")

    def test_evaluate_case_schema_violations(self):
        bad_cases = [
            ["not", "a", "dict"],
            {},
            {"operations": {}},
            {"operations": [{"op": "unknown"}]},
            {"operations": [{"op": "parse_path", "raw": 123}]},
            {"operations": [{"op": "parse_path", "raw": "<a@b.com>",
                             "role": "nope"}]},
            {"operations": [{"op": "session", "lines": "EHLO"}]},
            {"operations": [{"op": "session", "lines": ["EHLO", 1]}]},
            {"operations": [{"op": "session", "lines": [], "config": []}]},
            {"operations": [{"op": "session", "lines": [],
                             "config": {"max_recipients": True}}]},
            {"operations": [{"op": "session", "lines": [],
                             "config": {"max_message_bytes": 0}}]},
            {"operations": [{"op": "session", "lines": [],
                             "config": {"max_recipients": -2}}]},
            {"operations": [{"op": "session", "lines": [],
                             "config": {"max_message_bytes": "64"}}]},
            {"operations": [{"not": "an op"}]},
        ]
        for case in bad_cases:
            with self.subTest(case=case):
                rep = evaluate_case(case, default_name="unit")
                self.assertFalse(rep["valid"])
                self.assertEqual(rep["results"], [])
                self.assertTrue(rep["error"])

    def test_valid_minimal_config_and_naming(self):
        rep = evaluate_case(
            {"name": "named", "operations": [
                {"op": "session", "lines": [],
                 "config": {"max_message_bytes": 1, "max_recipients": 1}}
            ]},
            default_name="fallback",
        )
        self.assertTrue(rep["valid"], rep.get("error"))
        self.assertEqual(rep["name"], "named")
        self.assertEqual(rep["results"][0]["final_state"], "INIT")
        rep2 = evaluate_case({"operations": []}, default_name="fallback")
        self.assertTrue(rep2["valid"])
        self.assertEqual(rep2["name"], "fallback")


class SessionStateMachineTest(unittest.TestCase):
    def test_mail_before_greeting_is_503(self):
        res = run(["MAIL FROM:<early@example.com>"])
        self.assertEqual(codes(res), [503])
        self.assertEqual(res["final_state"], "INIT")
        self.assertEqual(res["transactions"], [])

    def test_rcpt_before_mail_is_503(self):
        res = run(["EHLO client.test", "RCPT TO:<bob@example.com>"])
        self.assertEqual(codes(res), [250, 503])
        self.assertEqual(res["transactions"], [])

    def test_data_without_recipients_is_503(self):
        res = run(["EHLO client.test", "DATA"])
        self.assertEqual(codes(res), [250, 503])
        res2 = run(["EHLO client.test", "MAIL FROM:<a@x.com>", "DATA"])
        self.assertEqual(codes(res2), [250, 250, 503])

    def test_unknown_command_is_500(self):
        res = run(["EHLO client.test", "FROBNICATE"])
        self.assertEqual(codes(res), [250, 500])

    def test_quit_closes_and_later_commands_get_503(self):
        res = run(["EHLO client.test", "QUIT", "NOOP",
                   "MAIL FROM:<a@x.com>", "RCPT TO:<b@x.com>"])
        self.assertEqual(codes(res), [250, 221, 503, 503, 503])
        self.assertEqual(res["final_state"], "CLOSED")

    def test_noop_in_init_and_after_quit(self):
        self.assertEqual(codes(run(["NOOP"])), [250])
        res = run(["QUIT", "NOOP"])
        self.assertEqual(codes(res), [221, 503])

    def test_rset_in_init_stays_init(self):
        res = run(["RSET"])
        self.assertEqual(codes(res), [250])
        self.assertEqual(res["final_state"], "INIT")

    def test_rset_clears_active_transaction(self):
        res = run([
            "EHLO client.test",
            "MAIL FROM:<a@x.com>",
            "RCPT TO:<b@x.com>",
            "RSET",
            "RCPT TO:<c@x.com>",
        ])
        self.assertEqual(codes(res), [250, 250, 250, 250, 503])
        self.assertEqual(res["final_state"], "GREETED")
        self.assertEqual(res["transactions"], [])

    def test_greeting_arguments_must_be_valid(self):
        self.assertEqual(codes(run(["EHLO"])), [501])
        self.assertEqual(codes(run(["EHLO bad_domain"])), [501])
        self.assertEqual(codes(run(["EHLO client.test extra"])), [501])
        self.assertEqual(codes(run(["HELO bad_domain"])), [501])
        # A failed greeting leaves the session un-greeted.
        res = run(["EHLO bad_domain", "MAIL FROM:<a@x.com>"])
        self.assertEqual(codes(res), [501, 503])
        self.assertFalse(res["esmtp"])

    def test_helo_disables_esmtp_ehlo_reenables(self):
        res = run(["HELO legacy.example.com", "EHLO relay.example.com"])
        self.assertEqual(codes(res), [250, 250])
        self.assertTrue(res["esmtp"])
        res2 = run(["EHLO relay.example.com", "HELO legacy.example.com"])
        self.assertTrue(res2["esmtp"] is False)

    def test_repeated_greeting_resets_pending_transaction(self):
        res = run([
            "EHLO relay.example.com",
            "MAIL FROM:<a@example.com>",
            "RCPT TO:<b@example.com>",
            "EHLO new-relay.example.com",
            "RCPT TO:<c@example.com>",
        ])
        self.assertEqual(codes(res), [250, 250, 250, 250, 503])
        self.assertEqual(res["transactions"], [])
        # HELO performs the same reset.
        res2 = run([
            "EHLO relay.example.com",
            "MAIL FROM:<a@example.com>",
            "HELO legacy.example.com",
            "RCPT TO:<c@example.com>",
        ])
        self.assertEqual(codes(res2), [250, 250, 250, 503])

    def test_data_and_rset_reject_extra_arguments(self):
        res = run([
            "EHLO client.test",
            "MAIL FROM:<a@x.com>",
            "RCPT TO:<b@x.com>",
            "DATA with-args",
            "DATA",
            ".",
        ])
        self.assertEqual(codes(res), [250, 250, 250, 501, 354, 250])
        self.assertEqual(len(res["transactions"]), 1)
        self.assertEqual(codes(run(["RSET now"])), [501])


class MailParameterTest(unittest.TestCase):
    def _mail_session(self, mail_line, config=None, tail=None):
        lines = ["EHLO client.example.com", mail_line,
                 "RCPT TO:<bob@example.com>", "DATA", "ok", "."]
        if tail is not None:
            lines = tail
        return run(lines, config)

    def test_valid_params_stored_normalized(self):
        res = self._mail_session(
            "MAIL FROM:<alice@example.com> SIZE=10 BODY=8bitmime"
        )
        self.assertEqual(codes(res), [250, 250, 250, 354, 250])
        params = res["transactions"][0]["esmtp_params"]
        self.assertEqual(params, {"SIZE": "10", "BODY": "8BITMIME"})

    def test_param_keys_case_insensitive(self):
        res = self._mail_session("MAIL FROM:<a@x.com> size=5 body=7bit")
        self.assertEqual(codes(res)[1], 250)
        self.assertEqual(
            res["transactions"][0]["esmtp_params"],
            {"SIZE": "5", "BODY": "7BIT"},
        )

    def test_params_after_helo_are_rejected(self):
        res = run([
            "HELO legacy.example.com",
            "MAIL FROM:<a@example.com> SIZE=10",
            "QUIT",
        ])
        self.assertEqual(codes(res), [250, 501, 221])
        self.assertEqual(res["transactions"], [])
        self.assertFalse(res["esmtp"])

    def test_unknown_param_is_555(self):
        res = self._mail_session("MAIL FROM:<a@x.com> FOO=bar")
        self.assertEqual(codes(res)[1], 555)
        self.assertEqual(res["transactions"], [])

    def test_duplicate_parameter_key_is_501(self):
        for line in (
            "MAIL FROM:<a@x.com> SIZE=1 SIZE=2",
            "MAIL FROM:<a@x.com> size=1 SIZE=2",
            "MAIL FROM:<a@x.com> BODY=7BIT BODY=8BITMIME",
        ):
            with self.subTest(line=line):
                res = self._mail_session(line)
                self.assertEqual(codes(res)[1], 501)

    def test_malformed_size_values_are_501(self):
        for value in ("abc", "-1", "+1", "", "1.5", "0x10"):
            line = "MAIL FROM:<a@x.com> SIZE=" + value
            with self.subTest(value=value):
                res = self._mail_session(line)
                self.assertEqual(codes(res)[1], 501, line)

    def test_malformed_body_value_is_501(self):
        for value in ("7BITX", "8BIT", "BINARY", ""):
            line = "MAIL FROM:<a@x.com> BODY=" + value
            with self.subTest(value=value):
                res = self._mail_session(line)
                self.assertEqual(codes(res)[1], 501, line)

    def test_parameter_without_equals_is_501(self):
        res = self._mail_session("MAIL FROM:<a@x.com> BOGUS")
        self.assertEqual(codes(res)[1], 501)

    def test_advertised_size_over_config_is_552(self):
        res = run([
            "EHLO client.example.com",
            "MAIL FROM:<a@x.com> SIZE=11",
            "MAIL FROM:<a@x.com>",
            "RCPT TO:<b@x.com>",
            "DATA",
            "x",
            ".",
        ], {"max_message_bytes": 10})
        self.assertEqual(codes(res), [250, 552, 250, 250, 354, 250])
        self.assertEqual(len(res["transactions"]), 1)
        self.assertEqual(res["transactions"][0]["mail_from"], "a@x.com")

    def test_advertised_size_at_boundary_accepted(self):
        res = self._mail_session(
            "MAIL FROM:<a@x.com> SIZE=10", {"max_message_bytes": 10}
        )
        self.assertEqual(codes(res)[1], 250)
        self.assertEqual(len(res["transactions"]), 1)


class RecipientTest(unittest.TestCase):
    def _session_with_rcpts(self, rcpts, config=None, body="hi"):
        lines = ["EHLO client.example.com", "MAIL FROM:<m@example.com>"]
        lines.extend("RCPT TO:" + rcpt for rcpt in rcpts)
        lines.extend(["DATA", body, "."])
        return run(lines, config)

    def test_duplicate_recipient_dedup_domain_case(self):
        res = self._session_with_rcpts(
            ["<User@Example.COM>", "<User@example.com>"]
        )
        rcpt_replies = [c for c in codes(res) if c in (250, 452, 501)]
        self.assertEqual(rcpt_replies[:2], [250, 250])
        txn = res["transactions"][0]
        self.assertEqual(txn["rcpt_to"], ["User@example.com"])

    def test_postmaster_dedup_case_insensitive(self):
        res = self._session_with_rcpts(
            ["<PostMaster>", "<postmaster>"]
        )
        self.assertEqual(codes(res)[2:4], [250, 250])
        self.assertEqual(res["transactions"][0]["rcpt_to"], ["postmaster"])

    def test_local_part_case_is_part_of_dedup_key(self):
        # The documented key is (local_part, domain.lower()); the local
        # part keeps its case, so differently-cased locals are distinct.
        res = self._session_with_rcpts(["<Alice@example.com>",
                                       "<alice@example.com>"])
        self.assertEqual(res["transactions"][0]["rcpt_to"],
                         ["Alice@example.com", "alice@example.com"])

    def test_recipient_quota_returns_452_without_aborting(self):
        res = self._session_with_rcpts(
            ["<a@example.com>", "<b@example.com>", "<c@example.com>"],
            {"max_recipients": 2},
        )
        self.assertEqual(codes(res),
                         [250, 250, 250, 250, 452, 354, 250])
        txn = res["transactions"][0]
        self.assertEqual(txn["rcpt_to"],
                         ["a@example.com", "b@example.com"])
        self.assertEqual(txn["body"], "hi")

    def test_duplicate_at_quota_is_still_accepted(self):
        res = self._session_with_rcpts(
            ["<a@example.com>", "<a@example.com>", "<b@example.com>"],
            {"max_recipients": 1},
        )
        self.assertEqual(codes(res),
                         [250, 250, 250, 250, 452, 354, 250])
        self.assertEqual(res["transactions"][0]["rcpt_to"],
                         ["a@example.com"])

    def test_bad_rcpt_path_is_501_and_does_not_advance(self):
        res = run([
            "EHLO client.example.com",
            "MAIL FROM:<m@example.com>",
            "RCPT TO:<>",
            "RCPT TO:<not-a-valid-path>",
            "DATA",
        ])
        self.assertEqual(codes(res), [250, 250, 501, 501, 503])
        self.assertEqual(res["transactions"], [])

    def test_default_recipient_limit(self):
        rcpts = ["<user%03d@example.com>" % i for i in range(101)]
        res = self._session_with_rcpts(rcpts)
        self.assertEqual(codes(res)[-3], 452)  # the 101st distinct RCPT
        self.assertEqual(len(res["transactions"][0]["rcpt_to"]), 100)


class DataFramingTest(unittest.TestCase):
    def _data_session(self, body_lines, config=None, terminate=True):
        lines = ["EHLO client.example.com", "MAIL FROM:<m@example.com>",
                 "RCPT TO:<r@example.com>", "DATA"]
        lines.extend(body_lines)
        if terminate:
            lines.append(".")
        return run(lines, config)

    def test_dot_unstuffing(self):
        res = self._data_session(["..dot line", "...two dots"])
        txn = res["transactions"][0]
        self.assertEqual(txn["body"], ".dot line\n..two dots")
        self.assertEqual(txn["bytes"], 23)  # 9+2 and 10+2 after unstuffing
        self.assertEqual(codes(res)[-1], 250)

    def test_double_dot_becomes_single_dot(self):
        res = self._data_session([".."])
        txn = res["transactions"][0]
        self.assertEqual(txn["body"], ".")
        self.assertEqual(txn["bytes"], 3)  # one content octet + CRLF

    def test_utf8_byte_count(self):
        res = self._data_session(["héllo"])  # 6 UTF-8 octets
        txn = res["transactions"][0]
        self.assertEqual(txn["body"], "héllo")
        self.assertEqual(txn["bytes"], 8)  # 6 + 2 for CRLF

    def test_empty_message(self):
        res = self._data_session([])
        txn = res["transactions"][0]
        self.assertEqual(txn["body"], "")
        self.assertEqual(txn["bytes"], 0)

    def test_oversize_body_emits_552_and_drops_transaction(self):
        res = self._data_session(["x" * 20], {"max_message_bytes": 10})
        self.assertEqual(codes(res)[-1], 552)
        self.assertEqual(res["transactions"], [])
        self.assertEqual(res["final_state"], "GREETED")  # returns to greeted

    def test_size_limit_boundary(self):
        # One content line "ab" => 2 payload octets + 2 for CRLF = 4.
        ok = self._data_session(["ab"], {"max_message_bytes": 4})
        self.assertEqual(codes(ok)[-1], 250)
        self.assertEqual(ok["transactions"][0]["bytes"], 4)
        too_big = self._data_session(["ab"], {"max_message_bytes": 3})
        self.assertEqual(codes(too_big)[-1], 552)
        self.assertEqual(too_big["transactions"], [])

    def test_unterminated_data_is_flagged(self):
        res = self._data_session(["first line", "second line"], terminate=False)
        self.assertTrue(res["unterminated_data"])
        self.assertEqual(res["final_state"], "DATA")
        self.assertEqual(res["transactions"], [])

    def test_data_returns_to_greeted_after_accept(self):
        res = run([
            "EHLO c", "MAIL FROM:<m@x.com>", "RCPT TO:<r@x.com>",
            "DATA", "body", ".",
            "MAIL FROM:<m2@x.com>", "RCPT TO:<r2@x.com>",
            "DATA", "body2", ".", "QUIT",
        ])
        self.assertEqual(codes(res),
                         [250, 250, 250, 354, 250, 250, 250, 354, 250, 221])
        self.assertEqual(len(res["transactions"]), 2)
        self.assertEqual([t["body"] for t in res["transactions"]],
                         ["body", "body2"])


class FixtureRegressionTest(unittest.TestCase):
    def _load(self, name):
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    def test_basic_fixture_end_to_end(self):
        rep = evaluate_case(self._load("basic_smtp.json"),
                            default_name="basic_smtp")
        self.assertTrue(rep["valid"], rep.get("error"))
        session = rep["results"][0]
        self.assertEqual(session["final_state"], "CLOSED")
        self.assertEqual(codes(session), [250, 250, 250, 354, 250, 221])
        self.assertEqual(session["transactions"][0]["bytes"], 7)

    def test_strict_rfc5321_fixture(self):
        rep = evaluate_case(self._load("strict_rfc5321.json"),
                            default_name="strict_rfc5321")
        self.assertTrue(rep["valid"], rep.get("error"))
        p_empty, p_postmaster, p_quoted, session1, session2 = rep["results"]

        self.assertEqual((p_empty["ok"], p_empty["normalized"]), (True, ""))
        self.assertEqual((p_postmaster["ok"], p_postmaster["normalized"]),
                         (True, "postmaster"))
        self.assertTrue(p_quoted["ok"])
        self.assertEqual(p_quoted["domain"], "[IPv6:2001:db8::1]")
        self.assertEqual(
            p_quoted["normalized"], r'"ops \"lead\""@[IPv6:2001:db8::1]'
        )

        self.assertEqual(
            codes(session1),
            [503, 250, 250, 250, 250, 250, 452, 354, 250, 221],
        )
        self.assertTrue(session1["esmtp"])
        self.assertFalse(session1["unterminated_data"])
        self.assertEqual(session1["final_state"], "CLOSED")
        self.assertEqual(session1["transactions"], [{
            "mail_from": "",
            "rcpt_to": ["User@example.com", "second@example.com"],
            "esmtp_params": {"SIZE": "30", "BODY": "8BITMIME"},
            "body": ".dot line\n..two dots",
            "bytes": 23,
        }])

        self.assertEqual(codes(session2), [250, 501, 221])
        self.assertFalse(session2["esmtp"])
        self.assertEqual(session2["transactions"], [])

    def test_cli_main_reports_fixture_and_exit_code(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = smtp_check.main([str(FIXTURES / "strict_rfc5321.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(smtp_check.main([]), 2)


if __name__ == "__main__":
    unittest.main()
