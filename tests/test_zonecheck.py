import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from zonecheck import audit_zone, parse_zone, normalize_origin
from zonecheck.engine import (
    has_illegal_wildcard,
    is_in_zone,
    parse_ttl_value,
    tokenize_zone,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "fixtures"
CLI_PATH = REPO_ROOT / "zonecheck_check.py"

SOA = "@ IN SOA ns1.example.com. admin.example.com. 2026010101 3600 600 86400 300\n"


def audit(text, origin="example.com.", default_ttl=300):
    return audit_zone(text, origin, default_ttl)


def codes(report):
    return {issue["code"] for issue in report["issues"]}


def issue_tuples(report):
    return {(i["code"], i["owner"], i["rtype"], i["target"]) for i in report["issues"]}


class TestParserBaseline(unittest.TestCase):
    def test_basic_parse_and_audit_clean(self):
        text = (
            "$TTL 600\n"
            "@ IN SOA ns1.example.com. hostmaster.example.com. 2026120501 3600 900 1209600 300\n"
            "  IN NS ns1.example.com.\n"
            "ns1 IN A 192.0.2.10\n"
        )
        p = parse_zone(text, "example.com.", 300)
        self.assertTrue(p["ok"], p)
        self.assertEqual(len(p["records"]), 3)
        a = audit_zone(text, "example.com.", 300)
        self.assertTrue(a["ok"])
        self.assertEqual(a["issue_count"], 0)

    def test_basic_cname_coexistence(self):
        text = (
            "@ 300 IN SOA ns1.example.com. admin.example.com. 1 3600 600 86400 300\n"
            "alias 300 IN CNAME target.example.com.\n"
            "alias 300 IN A 192.0.2.5\n"
        )
        a = audit_zone(text, "example.com.", 300)
        self.assertIn("CNAME_COEXISTENCE", codes(a))


class TestTokenizer(unittest.TestCase):
    def test_semicolon_inside_quotes_is_not_comment(self):
        recs = tokenize_zone('txt IN TXT "v=spf1; keep" "a;b"\n')
        self.assertEqual(len(recs), 1)
        self.assertIn('"v=spf1; keep"', recs[0].tokens)
        self.assertIn('"a;b"', recs[0].tokens)

    def test_semicolon_outside_quotes_starts_comment(self):
        recs = tokenize_zone("@ IN A 192.0.2.1 ; comment ; with semicolons\n")
        self.assertEqual(recs[0].tokens, ["@", "IN", "A", "192.0.2.1"])

    def test_parentheses_join_multiple_lines(self):
        text = "@ IN SOA ns1 h (\n  1 2 3 4 5\n)\n"
        recs = tokenize_zone(text)
        self.assertEqual(len(recs), 1)
        self.assertIn("(", recs[0].tokens)
        self.assertIn(")", recs[0].tokens)
        self.assertEqual(recs[0].lineno, 1)

    def test_indented_continuation_record_marked(self):
        recs = tokenize_zone("@ IN NS ns1.example.com.\n  IN NS ns2.example.com.\n")
        self.assertFalse(recs[0].owner_omitted)
        self.assertTrue(recs[1].owner_omitted)
        self.assertEqual(recs[1].lineno, 2)

    def test_unmatched_paren_and_unterminated_quote(self):
        from zonecheck.engine import ZoneParseError
        with self.assertRaises(ZoneParseError):
            tokenize_zone("@ IN SOA a b ( 1 2 3\n")
        with self.assertRaises(ZoneParseError):
            tokenize_zone('txt IN TXT "oops\n')
        with self.assertRaises(ZoneParseError):
            tokenize_zone("@ IN A 1.2.3.4 )\n")


class TestTtlDuration(unittest.TestCase):
    def test_duration_units(self):
        self.assertEqual(parse_ttl_value("0"), 0)
        self.assertEqual(parse_ttl_value("300"), 300)
        self.assertEqual(parse_ttl_value("30s"), 30)
        self.assertEqual(parse_ttl_value("15m"), 900)
        self.assertEqual(parse_ttl_value("1h"), 3600)
        self.assertEqual(parse_ttl_value("1d"), 86400)
        self.assertEqual(parse_ttl_value("2w"), 1209600)
        self.assertEqual(parse_ttl_value("1d12h"), 129600)
        self.assertEqual(parse_ttl_value("1h30m"), 5400)

    def test_duration_rejects_bad(self):
        from zonecheck.engine import ZoneParseError
        for bad in ("", "1x", "abc", "-5", "99999999999"):
            with self.assertRaises(ZoneParseError, msg=bad):
                parse_ttl_value(bad)

    def test_ttl_orders_and_inheritance(self):
        text = (
            "$TTL 1d12h\n"
            "@ IN 30m SOA ns1.example.com. admin.example.com. 1 1h 15m 2w 5m\n"
            "a IN A 192.0.2.1\n"
            "b 2w IN A 192.0.2.2\n"
            "c 15m IN A 192.0.2.3\n"
            "d IN 30s A 192.0.2.4\n"
        )
        p = parse_zone(text, "example.com.", None)
        self.assertTrue(p["ok"], p)
        by_owner = {r["owner"]: r for r in p["records"] if r["rtype"] == "A"}
        self.assertEqual(by_owner["a.example.com."]["ttl"], 129600)
        self.assertEqual(by_owner["b.example.com."]["ttl"], 1209600)
        self.assertEqual(by_owner["c.example.com."]["ttl"], 900)
        self.assertEqual(by_owner["d.example.com."]["ttl"], 30)
        soa = next(r for r in p["records"] if r["rtype"] == "SOA")
        self.assertEqual(soa["ttl"], 1800)  # explicit 30m before type
        self.assertEqual(soa["rdata"]["refresh"], 3600)   # 1h
        self.assertEqual(soa["rdata"]["retry"], 900)     # 15m
        self.assertEqual(soa["rdata"]["expire"], 1209600)  # 2w
        self.assertEqual(soa["rdata"]["minimum"], 300)    # 5m

    def test_default_ttl_when_no_directive(self):
        p = parse_zone(SOA + "ns1 IN A 192.0.2.1\n", "example.com.", 300)
        self.assertTrue(p["ok"], p)
        self.assertTrue(all(r["ttl"] == 300 for r in p["records"]))

    def test_missing_ttl_is_error_code(self):
        p = parse_zone("@ IN NS ns1.example.com.\n", "example.com.", None)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "MISSING_TTL")
        self.assertEqual(p["records"], [])

    def test_ttl_directive_rescues_missing_default(self):
        p = parse_zone("$TTL 60\n@ IN NS ns1.example.com.\n", "example.com.", None)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["records"][0]["ttl"], 60)

    def test_malformed_ttl_token_is_syntax_error(self):
        p = parse_zone("@ IN 30x SOA ns1.example.com. a.example.com. 1 2 3 4 5\n",
                      "example.com.", 300)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "SYNTAX_ERROR")

    def test_bool_default_ttl_rejected(self):
        p = parse_zone(SOA, "example.com.", True)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "SYNTAX_ERROR")


class TestNamesAndOrigins(unittest.TestCase):
    def test_at_relative_and_origin_expansion(self):
        text = (
            "@ IN NS ns1\n"
            "www IN CNAME app\n"
            "$ORIGIN sub\n"
            "api IN AAAA 2001:db8::1\n"
        )
        p = parse_zone(text, "example.com.", 300)
        self.assertTrue(p["ok"], p)
        by = {(r["rtype"], r["owner"]): r for r in p["records"]}
        self.assertIn(("NS", "example.com."), by)
        self.assertEqual(by[("NS", "example.com.")]["rdata"]["target"], "ns1.example.com.")
        self.assertEqual(by[("CNAME", "www.example.com.")]["rdata"]["target"], "app.example.com.")
        self.assertIn(("AAAA", "api.sub.example.com."), by)
        self.assertEqual(by[("AAAA", "api.sub.example.com.")]["rdata"]["address"], "2001:db8::1")
        self.assertEqual(p["origin"], "example.com.")

    def test_absolute_origin_and_root(self):
        self.assertEqual(normalize_origin("example.com"), "example.com.")
        self.assertEqual(normalize_origin("EXAMPLE.COM."), "example.com.")
        self.assertEqual(normalize_origin("."), ".")
        p = parse_zone("@ IN NS ns1.example.com.\n", ".", 300)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["origin"], ".")
        self.assertEqual(p["records"][0]["owner"], ".")

    def test_escape_and_case_normalization(self):
        p = parse_zone("WWW\\065.EXAMPLE.COM. IN A 192.0.2.1\n", "example.com.", 300)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["records"][0]["owner"], "wwwa.example.com.")

    def test_label_length_limits(self):
        long_label = "a" * 64
        p = parse_zone(f"{long_label}.example.com. IN A 192.0.2.1\n", "example.com.", 300)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "SYNTAX_ERROR")

    def test_total_name_length_limit(self):
        name = ".".join(["a" * 63] * 4) + "."
        p = parse_zone(f"{name} IN A 192.0.2.1\n", "example.com.", 300)
        self.assertFalse(p["ok"])
        self.assertEqual(p["error_code"], "SYNTAX_ERROR")

    def test_illegal_origin_rejected(self):
        from zonecheck.engine import ZoneParseError
        with self.assertRaises(ZoneParseError):
            normalize_origin("bad origin!!")

    def test_in_zone_boundary_semantics(self):
        apex = "example.com."
        self.assertTrue(is_in_zone("example.com.", apex))
        self.assertTrue(is_in_zone("www.example.com.", apex))
        self.assertTrue(is_in_zone("a.b.example.com.", apex))
        # The classic suffix trap: "notexample.com." must NOT be in zone.
        self.assertFalse(is_in_zone("notexample.com.", apex))
        self.assertFalse(is_in_zone("evil.org.", apex))
        self.assertTrue(is_in_zone("anything.", "."))

    def test_wildcard_predicate(self):
        self.assertFalse(has_illegal_wildcard("*.example.com."))
        self.assertFalse(has_illegal_wildcard("*.foo.example.com."))
        self.assertTrue(has_illegal_wildcard("a.*.example.com."))
        self.assertTrue(has_illegal_wildcard("foo*.example.com."))
        self.assertTrue(has_illegal_wildcard("*foo.example.com."))


class TestRdataParsing(unittest.TestCase):
    def test_a_and_aaaa_validation(self):
        text = (
            "v4 IN A 192.0.2.10\n"
            "v6 IN AAAA 2001:db8:0:0::1\n"
        )
        p = parse_zone(text, "example.com.", 300)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["records"][0]["rdata"]["address"], "192.0.2.10")
        self.assertEqual(p["records"][1]["rdata"]["address"], "2001:db8::1")

    def test_bad_addresses(self):
        for line in ("bad IN A 999.1.1.1\n", "bad IN AAAA 2001:db8::gg\n"):
            p = parse_zone(line, "example.com.", 300)
            self.assertFalse(p["ok"], line)
            self.assertEqual(p["error_code"], "SYNTAX_ERROR")

    def test_mx_srv_soa_shapes(self):
        text = (
            "@ IN MX 10 MAIL.EXAMPLE.COM.\n"
            "_sip._tcp IN SRV 10 20 5060 sip.example.com.\n"
            "@ IN SOA ns1.example.com. hostmaster.example.com. 1 3600 900 1209600 300\n"
        )
        p = parse_zone(text, "example.com.", 300)
        self.assertTrue(p["ok"], p)
        mx = p["records"][0]["rdata"]
        self.assertEqual(mx, {"preference": 10, "exchange": "mail.example.com."})
        srv = p["records"][1]["rdata"]
        self.assertEqual((srv["priority"], srv["weight"], srv["port"], srv["target"]),
                         (10, 20, 5060, "sip.example.com."))

    def test_txt_multi_segment_and_length_limit(self):
        ok = parse_zone('t IN TXT "abc" "def"\n', "example.com.", 300)
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["records"][0]["rdata"]["strings"], ["abc", "def"])
        self.assertEqual(ok["records"][0]["rdata"]["text"], "abcdef")

        big = "x" * 256
        too_long = parse_zone(f't IN TXT "{big}"\n', "example.com.", 300)
        self.assertFalse(too_long["ok"])
        self.assertEqual(too_long["error_code"], "SYNTAX_ERROR")

        boundary = "y" * 255
        at_limit = parse_zone(f't IN TXT "{boundary}"\n', "example.com.", 300)
        self.assertTrue(at_limit["ok"], at_limit)

    def test_unsupported_directive_and_missing_type(self):
        p = parse_zone("$INCLUDE /etc/hosts\n", "example.com.", 300)
        self.assertFalse(p["ok"])
        p2 = parse_zone("@ IN 300\n", "example.com.", 300)
        self.assertFalse(p2["ok"])

    def test_strict_fixture_parse_regression(self):
        payload = json.loads((FIXTURES_DIR / "strict_zone.json").read_text(encoding="utf-8"))
        op = payload["operations"][0]
        p = parse_zone(op["zone_text"], op["origin"], op["default_ttl"])
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["origin"], "example.com.")
        self.assertEqual(len(p["records"]), 5)
        by_type = {r["rtype"]: r for r in p["records"]}
        soa = by_type["SOA"]
        self.assertEqual(soa["owner"], "example.com.")
        self.assertEqual(soa["ttl"], 1800)  # IN 30m
        self.assertEqual(soa["line"], 2)
        self.assertEqual(soa["rdata"]["mname"], "ns1.example.com.")
        self.assertEqual(soa["rdata"]["rname"], "hostmaster.example.com.")
        self.assertEqual(soa["rdata"]["serial"], 2026120502)
        self.assertEqual((soa["rdata"]["refresh"], soa["rdata"]["retry"],
                          soa["rdata"]["expire"], soa["rdata"]["minimum"]),
                         (3600, 900, 1209600, 300))
        ns = by_type["NS"]
        self.assertEqual(ns["owner"], "example.com.")  # indented inheritance
        self.assertEqual(ns["ttl"], 3600)             # $TTL 1h
        self.assertEqual(ns["rdata"]["target"], "ns1.example.com.")
        self.assertEqual(by_type["A"]["rdata"]["address"], "192.0.2.1")
        txt = by_type["TXT"]
        self.assertEqual(txt["rdata"]["strings"], ["v=spf1; (keep)", " ~all"])
        self.assertEqual(txt["rdata"]["text"], "v=spf1; (keep) ~all")
        aaaa = by_type["AAAA"]
        self.assertEqual(aaaa["owner"], "api.sub.example.com.")
        self.assertEqual(aaaa["rdata"]["address"], "2001:db8::1")


class TestSoaAndZoneOwnership(unittest.TestCase):
    def test_clean_zone_has_no_issues(self):
        text = SOA + "@ IN NS ns1.example.com.\nns1 IN A 192.0.2.1\n"
        a = audit(text)
        self.assertTrue(a["ok"], a["issues"])
        self.assertEqual(a["issue_count"], 0)
        self.assertEqual(a["record_count"], 3)

    def test_missing_soa(self):
        a = audit("@ IN NS ns1.example.com.\nns1 IN A 192.0.2.1\n")
        self.assertIn(("SOA_COUNT_ERROR", "example.com.", "SOA", None), issue_tuples(a))
        self.assertFalse(a["ok"])

    def test_multiple_apex_soa_reported_once(self):
        text = SOA + "@ IN SOA ns2.example.com. admin.example.com. 2 3600 600 86400 300\n"
        a = audit(text)
        tuples = [t for t in issue_tuples(a) if t[0] == "SOA_COUNT_ERROR"]
        self.assertEqual(tuples, [("SOA_COUNT_ERROR", "example.com.", "SOA", None)])

    def test_soa_at_non_apex(self):
        text = SOA + "child IN SOA ns1.example.com. admin.example.com. 1 3600 600 86400 300\n"
        a = audit(text)
        self.assertIn(("SOA_COUNT_ERROR", "child.example.com.", "SOA", None), issue_tuples(a))

    def test_out_of_zone_suffix_trap_and_external(self):
        text = (
            SOA
            + "notexample.com. IN A 192.0.2.99\n"
            + "evil.org. IN A 198.51.100.7\n"
        )
        a = audit(text)
        self.assertIn(("OUT_OF_ZONE_OWNER", "notexample.com.", "A", None), issue_tuples(a))
        self.assertIn(("OUT_OF_ZONE_OWNER", "evil.org.", "A", None), issue_tuples(a))
        # The look-alike must never be treated as an in-zone apex record.
        self.assertNotIn(("OUT_OF_ZONE_OWNER", "example.com.", "SOA", None), issue_tuples(a))

    def test_illegal_wildcard_positions(self):
        cases = {
            "a.*.example.com.": True,
            "foo*.example.com.": True,
            "*foo.example.com.": True,
            "*.example.com.": False,
            "*.foo.example.com.": False,
        }
        for owner, bad in cases.items():
            text = SOA + f"{owner} IN A 192.0.2.5\n"
            a = audit(text)
            has = any(i["code"] == "WILDCARD_INVALID" and i["owner"] == owner for i in a["issues"])
            self.assertEqual(has, bad, owner)


class TestCnameRules(unittest.TestCase):
    def test_coexistence_with_a(self):
        text = SOA + "alias IN CNAME target.example.com.\nalias IN A 192.0.2.5\n"
        a = audit(text)
        self.assertIn(("CNAME_COEXISTENCE", "alias.example.com.", "CNAME", None), issue_tuples(a))

    def test_multiple_cname_is_coexistence(self):
        text = SOA + "alias IN CNAME a.example.com.\nalias IN CNAME b.example.com.\n"
        a = audit(text)
        self.assertIn("CNAME_COEXISTENCE", codes(a))

    def test_cname_with_dnssec_meta_records_allowed(self):
        text = (
            SOA
            + "alias IN CNAME target.example.com.\n"
            + "alias IN RRSIG CNAME 5 1 300 20260101000000 20251201000000 12345 example.com. abcdef==\n"
            + "alias IN NSEC target.example.com. RRSIG\n"
            + "alias IN NSEC3 1 0 10 ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789ABCDEF A CNAME\n"
        )
        a = audit(text)
        self.assertNotIn("CNAME_COEXISTENCE", codes(a), a["issues"])

    def test_self_loop(self):
        text = SOA + "loop IN CNAME loop.example.com.\n"
        a = audit(text)
        self.assertIn(("CNAME_LOOP", "loop.example.com.", "CNAME", "loop.example.com."),
                      issue_tuples(a))
        self.assertNotIn("CNAME_CHAIN", codes(a))

    def test_two_node_mutual_loop(self):
        text = (
            SOA
            + "mail IN CNAME gw.example.com.\n"
            + "gw IN CNAME mail.example.com.\n"
        )
        a = audit(text)
        tuples = issue_tuples(a)
        self.assertIn(("CNAME_LOOP", "mail.example.com.", "CNAME", "gw.example.com."), tuples)
        self.assertIn(("CNAME_LOOP", "gw.example.com.", "CNAME", "mail.example.com."), tuples)
        self.assertNotIn("CNAME_CHAIN", codes(a))

    def test_linear_chain_reported_once_per_edge(self):
        text = (
            SOA
            + "a IN CNAME b.example.com.\n"
            + "b IN CNAME c.example.com.\n"
            + "c IN A 192.0.2.20\n"
        )
        a = audit(text)
        tuples = issue_tuples(a)
        self.assertIn(("CNAME_CHAIN", "a.example.com.", "CNAME", "b.example.com."), tuples)
        self.assertNotIn(("CNAME_CHAIN", "b.example.com.", "CNAME", "c.example.com."), tuples)
        self.assertNotIn("CNAME_LOOP", codes(a))

    def test_chain_into_loop_flags_alias_but_not_loop_edges_as_chain(self):
        text = (
            SOA
            + "a IN CNAME b.example.com.\n"
            + "b IN CNAME c.example.com.\n"
            + "c IN CNAME b.example.com.\n"
        )
        a = audit(text)
        tuples = issue_tuples(a)
        self.assertIn(("CNAME_CHAIN", "a.example.com.", "CNAME", "b.example.com."), tuples)
        self.assertIn(("CNAME_LOOP", "b.example.com.", "CNAME", "c.example.com."), tuples)
        self.assertIn(("CNAME_LOOP", "c.example.com.", "CNAME", "b.example.com."), tuples)
        self.assertNotIn(("CNAME_CHAIN", "b.example.com.", "CNAME", "c.example.com."), tuples)


class TestTargetAndRrsetRules(unittest.TestCase):
    def test_mx_uppercase_target_to_cname(self):
        text = (
            SOA
            + "mail IN CNAME gw.example.com.\n"
            + "@ IN MX 10 MAIL.EXAMPLE.COM.\n"
        )
        a = audit(text)
        self.assertIn(("CNAME_TARGET_VIOLATION", "example.com.", "MX", "mail.example.com."),
                      issue_tuples(a))

    def test_ns_and_srv_target_to_cname(self):
        text = (
            SOA
            + "ns1 IN CNAME realns.example.com.\n"
            + "@ IN NS ns1.example.com.\n"
            + "sip IN CNAME realsip.example.com.\n"
            + "_sip._tcp IN SRV 10 20 5060 sip.example.com.\n"
        )
        a = audit(text)
        tuples = issue_tuples(a)
        # Apex NS is still subject to the CNAME-target rule (only glue logic
        # skips the apex).
        self.assertIn(("CNAME_TARGET_VIOLATION", "example.com.", "NS", "ns1.example.com."), tuples)
        self.assertIn(("CNAME_TARGET_VIOLATION", "_sip._tcp.example.com.", "SRV", "sip.example.com."),
                      tuples)

    def test_null_mx_and_null_srv_exempt(self):
        text = (
            SOA
            + "@ IN MX 0 .\n"
            + "_blackhole._tcp IN SRV 0 0 0 .\n"
        )
        a = audit(text)
        self.assertNotIn("CNAME_TARGET_VIOLATION", codes(a), a["issues"])

    def test_mx_to_plain_a_is_fine(self):
        text = SOA + "mail IN A 192.0.2.20\n@ IN MX 10 mail.example.com.\n"
        a = audit(text)
        self.assertNotIn("CNAME_TARGET_VIOLATION", codes(a), a["issues"])

    def test_ttl_mismatch_one_per_rrset(self):
        text = (
            SOA
            + "www 300 IN A 192.0.2.5\n"
            + "www 600 IN A 192.0.2.6\n"
            + "mail 300 IN A 192.0.2.7\n"
            + "mail 300 IN A 192.0.2.8\n"
        )
        a = audit(text)
        ttl_issues = [i for i in a["issues"] if i["code"] == "TTL_MISMATCH"]
        self.assertEqual(ttl_issues, [{"code": "TTL_MISMATCH", "owner": "www.example.com.",
                                      "rtype": "A", "target": None}])

    def test_duplicate_rr_detection(self):
        # Identical A duplicates.
        a1 = audit(SOA + "dup IN A 192.0.2.1\ndup IN A 192.0.2.1\n")
        self.assertIn(("DUPLICATE_RR", "dup.example.com.", "A", None), issue_tuples(a1))
        # Domain fields are case-insensitive.
        a2 = audit(SOA + "dup IN NS NS1.EXAMPLE.COM.\ndup IN NS ns1.example.com.\n")
        self.assertIn(("DUPLICATE_RR", "dup.example.com.", "NS", None), issue_tuples(a2))
        # TXT compares bytes/text exactly: different case is not duplicate.
        a3 = audit(SOA + 't IN TXT "SPF"\nt IN TXT "spf"\n')
        self.assertNotIn("DUPLICATE_RR", codes(a3))
        a4 = audit(SOA + 't IN TXT "v=spf1 -all"\nt IN TXT "v=spf1 -all"\n')
        self.assertIn(("DUPLICATE_RR", "t.example.com.", "TXT", None), issue_tuples(a4))

    def test_dangling_ns_glue_missing_and_present(self):
        missing = audit(SOA + "child IN NS ns1.child.example.com.\n")
        self.assertIn(("DANGLING_NS_GLUE", "child.example.com.", "NS",
                       "ns1.child.example.com."), issue_tuples(missing))

        present = audit(SOA + "child IN NS ns1.child.example.com.\n"
                               + "ns1.child IN A 192.0.2.7\n")
        self.assertNotIn("DANGLING_NS_GLUE", codes(present), present["issues"])

        aaaa_glue = audit(SOA + "child IN NS ns1.child.example.com.\n"
                                + "ns1.child IN AAAA 2001:db8::7\n")
        self.assertNotIn("DANGLING_NS_GLUE", codes(aaaa_glue), aaaa_glue["issues"])

    def test_out_of_bailiwick_ns_needs_no_glue(self):
        text = SOA + "child2 IN NS ns1.other-net.example.\n"
        a = audit(text)
        self.assertNotIn("DANGLING_NS_GLUE", codes(a), a["issues"])

    def test_apex_ns_exempt_from_glue_check(self):
        # Apex NS target is in-bailiwick but the apex delegation rule does not
        # apply; and the target does have an A record here anyway.
        text = SOA + "@ IN NS ns1.example.com.\nns1 IN A 192.0.2.1\n"
        a = audit(text)
        self.assertNotIn("DANGLING_NS_GLUE", codes(a), a["issues"])

    def test_issues_sorted_and_deduped(self):
        text = (
            SOA
            + "evil.org. IN A 192.0.2.99\n"
            + "evil.org. IN A 192.0.2.99\n"
        )
        a = audit(text)
        tuples = [(i["code"], i["owner"], i["rtype"], i["target"] or "") for i in a["issues"]]
        self.assertEqual(tuples, sorted(tuples))
        self.assertEqual(len(tuples), len(set(tuples)))
        # Two identical out-of-zone records collapse to one issue tuple; the
        # duplicated rdata additionally yields DUPLICATE_RR.
        codes_seen = [i["code"] for i in a["issues"]]
        self.assertEqual(codes_seen.count("OUT_OF_ZONE_OWNER"), 1)
        self.assertIn("DUPLICATE_RR", codes_seen)

    def test_audit_propagates_parse_failure(self):
        a = audit_zone("@ IN NS ns1.example.com.\n", "example.com.", None)
        self.assertFalse(a["ok"])
        self.assertEqual(a["error_code"], "MISSING_TTL")
        self.assertEqual(a["record_count"], 0)
        self.assertEqual(a["issue_count"], 0)
        self.assertEqual(a["issues"], [])


class TestFixturesEndToEnd(unittest.TestCase):
    def _load_ops(self, name):
        payload = json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))
        return payload["name"], payload["operations"]

    def test_basic_fixture_audit_clean(self):
        _name, ops = self._load_ops("basic_zone.json")
        audit_op = ops[1]
        a = audit_zone(audit_op["zone_text"], audit_op["origin"], audit_op["default_ttl"])
        self.assertTrue(a["ok"], a["issues"])
        self.assertEqual(a["issue_count"], 0)
        self.assertEqual(a["record_count"], 5)

    def test_strict_fixture_audit_finds_all_faults(self):
        _name, ops = self._load_ops("strict_zone.json")
        audit_op = ops[1]
        a = audit_zone(audit_op["zone_text"], audit_op["origin"], audit_op["default_ttl"])
        self.assertFalse(a["ok"])
        self.assertEqual(a["record_count"], 10)
        expected = {
            ("CNAME_LOOP", "gw.example.com.", "CNAME", "mail.example.com."),
            ("CNAME_LOOP", "mail.example.com.", "CNAME", "gw.example.com."),
            ("CNAME_TARGET_VIOLATION", "example.com.", "MX", "mail.example.com."),
            ("DANGLING_NS_GLUE", "child.example.com.", "NS", "ns1.child.example.com."),
            ("OUT_OF_ZONE_OWNER", "notexample.com.", "A", None),
            ("TTL_MISMATCH", "www.example.com.", "A", None),
        }
        self.assertEqual(issue_tuples(a), expected)
        self.assertEqual(a["issue_count"], 6)
        # Output ordering follows the README sort contract.
        ordered = [(i["code"], i["owner"], i["rtype"], i["target"] or "") for i in a["issues"]]
        self.assertEqual(ordered, sorted(ordered))


class TestCli(unittest.TestCase):
    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(CLI_PATH), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )

    def test_no_args_exit_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr)

    def test_fixtures_exit_0_and_reports(self):
        proc = self._run_cli(str(FIXTURES_DIR / "basic_zone.json"),
                             str(FIXTURES_DIR / "strict_zone.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_zone", "strict_zone"])
        for report in reports:
            self.assertTrue(report["valid"], report)
            self.assertIsNone(report["error"])
        basic = reports[0]["results"]
        self.assertEqual(basic[0]["op"], "parse")
        self.assertTrue(basic[0]["ok"])
        self.assertTrue(basic[1]["ok"])
        self.assertEqual(basic[1]["issue_count"], 0)
        strict = reports[1]["results"]
        self.assertTrue(strict[0]["ok"])  # the formerly crashing strict parse
        self.assertEqual(strict[1]["issue_count"], 6)

    def test_invalid_json_file_exit_1(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          dir=str(REPO_ROOT), encoding="utf-8") as fh:
            fh.write("{not valid json")
            path = fh.name
        try:
            proc = self._run_cli(path)
            self.assertEqual(proc.returncode, 1)
            reports = json.loads(proc.stdout)
            self.assertEqual(len(reports), 1)
            self.assertFalse(reports[0]["valid"])
            self.assertIsNotNone(reports[0]["error"])
        finally:
            Path(path).unlink(missing_ok=True)

    def test_schema_violation_bad_origin_exit_1(self):
        payload = {"name": "bad_origin", "operations": [
            {"op": "parse", "origin": "bad origin!!", "zone_text": ""}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          dir=str(REPO_ROOT), encoding="utf-8") as fh:
            json.dump(payload, fh)
            path = fh.name
        try:
            proc = self._run_cli(path)
            self.assertEqual(proc.returncode, 1)
            reports = json.loads(proc.stdout)
            self.assertFalse(reports[0]["valid"])
            self.assertIn("origin", reports[0]["error"])
        finally:
            Path(path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
