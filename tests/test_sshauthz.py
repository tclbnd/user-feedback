import json
import unittest
from pathlib import Path

from sshauthz import SshAuthzError, evaluate_case, evaluate_login, parse_authorized_keys

KEY = "AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAA"
KT = "ssh-ed25519"
NOW = "2026-12-04T12:00:00Z"


def _request(**overrides):
    base = {
        "keytype": KT,
        "key_base64": KEY,
        "source_ip": "10.0.0.9",
        "now_utc": NOW,
    }
    base.update(overrides)
    return base


class BasicSshAuthzTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_sshauthz.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        d = rep["results"][0]["decision"]
        self.assertTrue(d["allowed"])
        self.assertTrue(d["pty_granted"])
        self.assertEqual(d["effective_command"], "uptime")


class OptionLexerTest(unittest.TestCase):
    """Regression: quoted values containing spaces/commas must stay intact."""

    def test_quoted_command_with_spaces_and_commas(self):
        line = 'command="/bin/backup --tags a,b",pty ' + f"{KT} {KEY} k"
        rec = parse_authorized_keys(line)[0]
        self.assertEqual(rec["command"], "/bin/backup --tags a,b")
        self.assertTrue(rec["capabilities"]["pty"])

    def test_quoted_from_list_keeps_internal_commas(self):
        line = 'from="10.0.0.0/8,!10.0.0.5" ' + f"{KT} {KEY}"
        rec = parse_authorized_keys(line)[0]
        self.assertEqual(rec["from"], [["10.0.0.0/8", "!10.0.0.5"]])

    def test_supported_escapes_are_decoded(self):
        line = r'command="say \"hi\", then \\done"' + f" {KT} {KEY}"
        rec = parse_authorized_keys(line)[0]
        self.assertEqual(rec["command"], 'say "hi", then \\done')

    def test_unsupported_escape_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'command="bad\\nvalue" {KT} {KEY}')

    def test_unterminated_quote_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'command="oops {KT} {KEY}')

    def test_empty_options_rejected(self):
        for bad in (",pty", "pty,", "pty,,no-pty"):
            with self.subTest(bad=bad):
                with self.assertRaises(SshAuthzError):
                    parse_authorized_keys(f"{bad} {KT} {KEY}")

    def test_whitespace_outside_quotes_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'pty, command="/x" {KT} {KEY}')

    def test_unknown_option_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f"bogus {KT} {KEY}")

    def test_boolean_with_value_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'pty="yes" {KT} {KEY}')

    def test_value_option_must_be_quoted(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f"command=/bin/x {KT} {KEY}")

    def test_option_names_are_case_insensitive(self):
        rec = parse_authorized_keys(f'RESTRICT,PTY {KT} {KEY}')[0]
        self.assertFalse(rec["capabilities"]["user_rc"])
        self.assertTrue(rec["capabilities"]["pty"])

    def test_environment_merges_and_overrides(self):
        line = (
            'environment="A=1",environment="B=2",environment="A=3" '
            f"{KT} {KEY}"
        )
        rec = parse_authorized_keys(line)[0]
        self.assertEqual(rec["environment"], {"A": "3", "B": "2"})

    def test_environment_bad_name_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'environment="1BAD=x" {KT} {KEY}')

    def test_permitopen_normalization(self):
        line = (
            'permitopen="Example.COM:443",permitopen="[2001:0db8::1]:*" '
            f"{KT} {KEY}"
        )
        rec = parse_authorized_keys(line)[0]
        self.assertEqual(
            rec["permitopen"],
            [
                {"host": "example.com", "port": 443},
                {"host": "2001:db8::1", "port": "*"},
            ],
        )

    def test_permitopen_bad_port_rejected(self):
        for bad in ("host:0", "host:65536", "host:007", "host:abc"):
            with self.subTest(bad=bad):
                with self.assertRaises(SshAuthzError):
                    parse_authorized_keys(f'permitopen="{bad}" {KT} {KEY}')

    def test_principals_dedup_preserves_order(self):
        line = 'principals="b,a,b,c" ' + f"{KT} {KEY}"
        rec = parse_authorized_keys(line)[0]
        self.assertEqual(rec["principals"], ["b", "a", "c"])

    def test_duplicate_command_and_expiry_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'command="a",command="b" {KT} {KEY}')
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(
                f'expiry-time="20260101",expiry-time="20260102" {KT} {KEY}'
            )

    def test_expiry_formats_normalized_to_utc(self):
        cases = {
            "20261204": "2026-12-04T00:00:00Z",
            "202612041230": "2026-12-04T12:30:00Z",
            "20261204123045Z": "2026-12-04T12:30:45Z",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                rec = parse_authorized_keys(
                    f'expiry-time="{raw}" {KT} {KEY}'
                )[0]
                self.assertEqual(rec["expiry_time"], expected)

    def test_expiry_invalid_calendar_date_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'expiry-time="20260230" {KT} {KEY}')


class CapabilityAndRestrictTest(unittest.TestCase):
    def test_restrict_zeros_all_capabilities(self):
        rec = parse_authorized_keys(f"restrict {KT} {KEY}")[0]
        self.assertEqual(
            set(rec["capabilities"].values()), {False}
        )

    def test_restrict_then_positive_switch_reopens_single_capability(self):
        """Regression: restrict,pty must re-enable pty only."""
        rec = parse_authorized_keys(f"restrict,pty {KT} {KEY}")[0]
        self.assertTrue(rec["capabilities"]["pty"])
        self.assertFalse(rec["capabilities"]["port_forwarding"])
        self.assertFalse(rec["capabilities"]["agent_forwarding"])
        self.assertFalse(rec["capabilities"]["x11_forwarding"])
        self.assertFalse(rec["capabilities"]["user_rc"])

    def test_no_flag_is_monotonic_over_positive_flag(self):
        rec = parse_authorized_keys(f"pty,no-pty,pty {KT} {KEY}")[0]
        self.assertFalse(rec["capabilities"]["pty"])

    def test_default_capabilities_all_enabled(self):
        rec = parse_authorized_keys(f"{KT} {KEY}")[0]
        self.assertEqual(set(rec["capabilities"].values()), {True})


class FromMatchingTest(unittest.TestCase):
    """Regression: negative-only from lists must deny, never implicitly allow."""

    def test_negative_only_list_denies_everybody(self):
        text = f'restrict,from="!10.0.0.0/8" {KT} {KEY}'
        decision = evaluate_login(text, _request(source_ip="192.0.2.10"))
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], "SOURCE_DENIED")

    def test_negative_list_blocks_matching_subnet(self):
        text = f'from="!10.0.0.0/8" {KT} {KEY}'
        decision = evaluate_login(text, _request(source_ip="10.255.255.255"))
        self.assertEqual(decision["reason"], "SOURCE_DENIED")

    def test_positive_and_negative_combined(self):
        text = f'from="10.0.0.0/8,!10.0.0.5" {KT} {KEY}'
        allowed = evaluate_login(text, _request(source_ip="10.0.0.9"))
        self.assertTrue(allowed["allowed"])
        denied = evaluate_login(text, _request(source_ip="10.0.0.5"))
        self.assertEqual(denied["reason"], "SOURCE_DENIED")
        outside = evaluate_login(text, _request(source_ip="192.0.2.9"))
        self.assertEqual(outside["reason"], "SOURCE_DENIED")

    def test_multiple_from_lists_are_logical_and(self):
        text = f'from="10.0.0.0/8",from="10.0.0.0/24" {KT} {KEY}'
        inside = evaluate_login(text, _request(source_ip="10.0.0.7"))
        self.assertTrue(inside["allowed"])
        outside = evaluate_login(text, _request(source_ip="10.1.0.7"))
        self.assertEqual(outside["reason"], "SOURCE_DENIED")

    def test_ipv6_cidr_and_version_mismatch(self):
        text = f'from="2001:db8::/32" {KT} {KEY}'
        v6 = evaluate_login(text, _request(source_ip="2001:db8::1234"))
        self.assertTrue(v6["allowed"])
        v4 = evaluate_login(text, _request(source_ip="10.0.0.9"))
        self.assertEqual(v4["reason"], "SOURCE_DENIED")

    def test_wildcard_matches_host_and_ip(self):
        text = f'from="*.example.com,192.0.2.*" {KT} {KEY}'
        via_host = evaluate_login(
            text,
            _request(source_ip="198.51.100.7", source_host="bastion.example.com"),
        )
        self.assertTrue(via_host["allowed"])
        via_ip = evaluate_login(text, _request(source_ip="192.0.2.77"))
        self.assertTrue(via_ip["allowed"])
        denied = evaluate_login(
            text, _request(source_ip="198.51.100.8", source_host="evil.other.org")
        )
        self.assertEqual(denied["reason"], "SOURCE_DENIED")

    def test_square_brackets_are_literal_in_wildcards(self):
        text = f'from="host[1].example.com" {KT} {KEY}'
        hit = evaluate_login(
            text,
            _request(source_ip="10.0.0.1", source_host="host[1].example.com"),
        )
        self.assertTrue(hit["allowed"])
        miss = evaluate_login(
            text,
            _request(source_ip="10.0.0.2", source_host="host1.example.com"),
        )
        self.assertEqual(miss["reason"], "SOURCE_DENIED")

    def test_empty_negation_pattern_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f'from="10.0.0.0/8,!" {KT} {KEY}')

    def test_no_from_option_allows_any_source(self):
        decision = evaluate_login(f"{KT} {KEY}", _request(source_ip="8.8.8.8"))
        self.assertTrue(decision["allowed"])


class ExpiryTest(unittest.TestCase):
    def _text(self, raw):
        return f'expiry-time="{raw}" {KT} {KEY}'

    def test_login_exactly_at_expiry_second_is_denied(self):
        """Regression: now >= expiry (not strictly greater) expires the key."""
        decision = evaluate_login(
            self._text("20261204120000Z"), _request(now_utc=NOW)
        )
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], "KEY_EXPIRED")

    def test_login_one_second_before_expiry_allowed(self):
        decision = evaluate_login(
            self._text("20261204120001Z"), _request(now_utc=NOW)
        )
        self.assertTrue(decision["allowed"])

    def test_login_after_expiry_denied(self):
        decision = evaluate_login(
            self._text("20261204115959Z"), _request(now_utc=NOW)
        )
        self.assertEqual(decision["reason"], "KEY_EXPIRED")


class MultiLineSameKeyTest(unittest.TestCase):
    """Regression: every same-key line is a candidate, not only the first."""

    def test_second_matching_line_grants_access(self):
        text = (
            f'from="172.16.0.0/12" {KT} {KEY} seg-a\n'
            f'from="10.0.0.0/8" {KT} {KEY} seg-b\n'
        )
        decision = evaluate_login(text, _request(source_ip="10.0.0.9"))
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["matched_line"], 2)

    def test_first_line_denied_second_allowed_picks_second(self):
        text = (
            f'from="!10.0.0.0/8" {KT} {KEY} block\n'
            f'pty {KT} {KEY} open\n'
        )
        decision = evaluate_login(text, _request(source_ip="10.0.0.9"))
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["matched_line"], 2)

    def test_all_lines_denied_reports_source_denied(self):
        text = (
            f'from="172.16.0.0/12" {KT} {KEY} seg-a\n'
            f'from="192.168.0.0/16" {KT} {KEY} seg-b\n'
        )
        decision = evaluate_login(text, _request(source_ip="10.0.0.9"))
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], "SOURCE_DENIED")

    def test_all_lines_expired_reports_key_expired(self):
        text = (
            f'expiry-time="20261204115959Z" {KT} {KEY} a\n'
            f'expiry-time="20261204110000Z" {KT} {KEY} b\n'
        )
        decision = evaluate_login(text, _request())
        self.assertEqual(decision["reason"], "KEY_EXPIRED")

    def test_expired_line_skipped_then_source_denied_wins(self):
        text = (
            f'expiry-time="20261204115959Z" {KT} {KEY} old\n'
            f'from="172.16.0.0/12" {KT} {KEY} seg\n'
        )
        decision = evaluate_login(text, _request(source_ip="10.0.0.9"))
        self.assertEqual(decision["reason"], "SOURCE_DENIED")

    def test_unknown_key_returns_key_not_found(self):
        decision = evaluate_login(f"{KT} {KEY}", _request(key_base64=KEY[:-1] + "Q"))
        self.assertEqual(decision["reason"], "KEY_NOT_FOUND")


class GrantDetailsTest(unittest.TestCase):
    def test_forced_command_overrides_requested_command(self):
        text = f'command="/bin/backup --tags a,b" {KT} {KEY}'
        decision = evaluate_login(
            text, _request(requested_command="rm -rf /")
        )
        self.assertTrue(decision["forced_command"])
        self.assertEqual(decision["effective_command"], "/bin/backup --tags a,b")

    def test_effective_command_falls_back_to_request(self):
        decision = evaluate_login(f"{KT} {KEY}", _request(requested_command="uptime"))
        self.assertFalse(decision["forced_command"])
        self.assertEqual(decision["effective_command"], "uptime")

    def test_pty_granted_requires_both_request_and_capability(self):
        restricted = evaluate_login(
            f"restrict {KT} {KEY}", _request(requested_pty=True)
        )
        self.assertFalse(restricted["pty_granted"])
        reopened = evaluate_login(
            f"restrict,pty {KT} {KEY}", _request(requested_pty=True)
        )
        self.assertTrue(reopened["pty_granted"])
        not_requested = evaluate_login(f"{KT} {KEY}", _request())
        self.assertFalse(not_requested["pty_granted"])

    def test_forward_granted_none_without_request(self):
        self.assertIsNone(evaluate_login(f"{KT} {KEY}", _request())["forward_granted"])

    def test_forward_permitopen_matching_ipv6_normalization(self):
        text = (
            f'restrict,port-forwarding,permitopen="[2001:db8::1]:443" {KT} {KEY}'
        )
        ok = evaluate_login(
            text, _request(requested_forward="[2001:0db8:0000::1]:443")
        )
        self.assertTrue(ok["forward_granted"])
        wrong_port = evaluate_login(
            text, _request(requested_forward="[2001:db8::1]:22")
        )
        self.assertFalse(wrong_port["forward_granted"])

    def test_forward_denied_when_capability_disabled(self):
        text = f'restrict,permitopen="host:443" {KT} {KEY}'
        decision = evaluate_login(text, _request(requested_forward="host:443"))
        self.assertFalse(decision["forward_granted"])

    def test_environment_keys_sorted(self):
        text = f'environment="Z=1",environment="A=2",environment="M=3" {KT} {KEY}'
        decision = evaluate_login(text, _request())
        self.assertEqual(list(decision["environment"].keys()), ["A", "M", "Z"])

    def test_requested_forward_wildcard_port_rejected(self):
        with self.assertRaises(SshAuthzError):
            evaluate_login(f"{KT} {KEY}", _request(requested_forward="host:*"))


class StructuralValidationTest(unittest.TestCase):
    def test_comments_and_blank_lines_skipped_and_line_numbers_physical(self):
        text = f"# comment\n\n{KT} {KEY} hello\n"
        recs = parse_authorized_keys(text)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["line"], 3)
        self.assertEqual(recs[0]["comment"], "hello")

    def test_crlf_line_splitting(self):
        recs = parse_authorized_keys(f"# c\r\n{KT} {KEY}\r\n")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["line"], 2)

    def test_bad_base64_rejected(self):
        for bad in ("abc", "abc@def==", "====", "ab=d", "AB=D"):
            with self.subTest(bad=bad):
                with self.assertRaises(SshAuthzError):
                    parse_authorized_keys(f"{KT} {bad}")
        # Genuinely valid base64 blobs decoding to >= 1 byte are accepted.
        for good in ("QUJD", "YWJj"):
            rec = parse_authorized_keys(f"{KT} {good}")[0]
            self.assertEqual(rec["key_base64"], good)

    def test_unknown_keytype_rejected(self):
        with self.assertRaises(SshAuthzError):
            parse_authorized_keys(f"ssh-dsa {KEY}")

    def test_request_schema_validation(self):
        with self.assertRaises(SshAuthzError):
            evaluate_login(f"{KT} {KEY}", {})
        with self.assertRaises(SshAuthzError):
            evaluate_login(f"{KT} {KEY}", _request(source_ip="not-an-ip"))
        with self.assertRaises(SshAuthzError):
            evaluate_login(f"{KT} {KEY}", _request(now_utc="2026-12-04 12:00:00"))
        with self.assertRaises(SshAuthzError):
            evaluate_login(f"{KT} {KEY}", _request(requested_pty="yes"))

    def test_evaluate_case_validation(self):
        with self.assertRaises(SshAuthzError):
            evaluate_case({"name": "", "operations": []})
        with self.assertRaises(SshAuthzError):
            evaluate_case({"name": "x", "operations": [{"op": "frobnicate"}]})


if __name__ == "__main__":
    unittest.main()
