"""Unit and regression tests for the RFC 6265bis cookiejarlib engine.

Covers the audit fixture golden behaviour plus every rule documented in
README.md: nameless cookies, size/control-char rejection, lenient dates and
expiry deletion, domain/path scope (public suffixes, trailing dots, IP
literals, label-boundary prefixes), security prefixes, HTTPS overwrite
protection, SameSite filtering, creation-time/order preservation, send
ordering and HttpOnly script isolation, and case/CLI validation.
"""
import calendar
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cookie_eval  # noqa: E402
from cookiejarlib import (  # noqa: E402
    CookieError,
    CookieJar,
    default_path,
    domain_matches,
    evaluate_case,
    is_ip_literal,
    is_valid_host,
    normalize_public_suffixes,
    parse_cookie_date,
    parse_request_url,
    parse_set_cookie,
    path_matches,
)

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def parse(header, url="https://app.example.com/app/dashboard", now=1700000000,
          suffixes=()):
    return parse_set_cookie(header, url, now, normalize_public_suffixes(suffixes))


class BasicCookieJarTest(unittest.TestCase):
    """The original basic_cookie scenario must keep working."""

    def test_basic_cookie_receive_and_send(self):
        case = load_fixture("basic_cookie.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        self.assertEqual(report["results"][2]["header"], "session=tok_01; theme=dark")
        self.assertEqual(report["results"][3]["header"], "theme=dark")

    def test_basic_cookie_snapshot(self):
        case = load_fixture("basic_cookie.json")
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        snap = report["results"][4]
        self.assertEqual(snap["count"], 2)
        self.assertEqual([c["name"] for c in snap["cookies"]], ["session", "theme"])
        # Max-Age takes effect and creation time is the receive timestamp.
        session = snap["cookies"][1] if snap["cookies"][0]["name"] == "theme" else snap["cookies"][0]
        by_name = {c["name"]: c for c in snap["cookies"]}
        self.assertEqual(by_name["session"]["expiry_time"], 1700003600)
        self.assertEqual(by_name["session"]["creation_time"], 1700000000)
        self.assertTrue(by_name["session"]["secure"])
        self.assertTrue(by_name["session"]["http_only"])
        self.assertEqual(by_name["theme"]["domain"], "example.com")
        self.assertFalse(by_name["theme"]["host_only"])


class SecurityJarGoldenTest(unittest.TestCase):
    """Exact golden contract for the multi-tenant audit fixture."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("security_jar.json"))
        cls.results = cls.report["results"]

    def test_case_is_valid_despite_protocol_rejections(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.results), 21)

    def test_receive_outcomes(self):
        r = self.results
        # 0: nameless cookie stored with name="" and explicit Path=/app.
        self.assertTrue(r[0]["stored"])
        self.assertFalse(r[0]["deleted"])
        self.assertEqual(r[0]["cookie"]["name"], "")
        self.assertEqual(r[0]["cookie"]["value"], "bare_flag_v1")
        self.assertEqual(r[0]["cookie"]["path"], "/app")
        self.assertEqual(r[0]["cookie"]["creation_time"], 1700000000)

        # 1: BEL control character -> protocol rejection.
        self.assertEqual(r[1], {"op": "receive", "stored": False,
                               "deleted": False, "cookie": None})

        # 2: prefs v1: Max-Age (600) wins over the 2035 Expires.
        self.assertTrue(r[2]["stored"])
        self.assertEqual(r[2]["cookie"]["expiry_time"], 1700000601)
        self.assertEqual(r[2]["cookie"]["creation_time"], 1700000001)
        self.assertEqual(r[2]["cookie"]["domain"], "example.com")
        self.assertFalse(r[2]["cookie"]["host_only"])

        # 3: legacy v1: invalid Max-Age ignored, lenient Expires year 30 -> 2030.
        self.assertEqual(r[3]["cookie"]["expiry_time"], 1905062950)

        # 4: public suffix Domain=co.uk from shop.co.uk rejected.
        self.assertFalse(r[4]["stored"])
        # 5: trailing-dot Domain=example.com. rejected.
        self.assertFalse(r[5]["stored"])
        # 6: IP suffix spoof Domain=168.1.10 against 192.168.1.10 rejected.
        self.assertFalse(r[6]["stored"])

        # 7: exact IP Domain accepted and downgraded to host-only.
        self.assertTrue(r[7]["stored"])
        self.assertEqual(r[7]["cookie"]["domain"], "192.168.1.10")
        self.assertTrue(r[7]["cookie"]["host_only"])

        # 8: scoped without Path gets RFC default path /app from /app/dashboard.
        self.assertEqual(r[8]["cookie"]["path"], "/app")
        self.assertTrue(r[8]["cookie"]["host_only"])

        # 9: __Host- without explicit Path=/ rejected.
        self.assertFalse(r[9]["stored"])

        # 10: valid __Host- cookie stored with HttpOnly + Strict.
        self.assertTrue(r[10]["stored"])
        host = r[10]["cookie"]
        self.assertEqual(host["name"], "__Host-sid")
        self.assertEqual(host["value"], "h1")
        self.assertTrue(host["secure"])
        self.assertTrue(host["http_only"])
        self.assertEqual(host["same_site"], "Strict")
        self.assertEqual(host["creation_time"], 1700000005)

        # 11: HTTP overwrite of the secure __Host- entry refused.
        self.assertFalse(r[11]["stored"])
        self.assertFalse(r[11]["deleted"])
        self.assertIsNone(r[11]["cookie"])

        # 12: __Secure- with Secure + SameSite=None accepted.
        self.assertTrue(r[12]["stored"])
        self.assertEqual(r[12]["cookie"]["same_site"], "None")
        self.assertTrue(r[12]["cookie"]["secure"])

        # 13: SameSite=None without Secure rejected.
        self.assertFalse(r[13]["stored"])

        # 14: prefs v2 overwrites v1 but preserves creation time/order.
        self.assertTrue(r[14]["stored"])
        self.assertEqual(r[14]["cookie"]["value"], "v2")
        self.assertEqual(r[14]["cookie"]["expiry_time"], 1700000620)
        self.assertEqual(r[14]["cookie"]["creation_time"], 1700000001)

        # 19: Max-Age=0 deletion of legacy.
        self.assertFalse(r[19]["stored"])
        self.assertTrue(r[19]["deleted"])
        self.assertIsNone(r[19]["cookie"])

    def test_send_same_site_apple_path_boundary(self):
        # /apple must not prefix-match cookie path /app.
        send = self.results[15]
        self.assertEqual(
            send["header"],
            "prefs=v2; legacy=v1; __Host-sid=h1; __Secure-xs=x1",
        )
        self.assertEqual([c["name"] for c in send["cookies"]],
                         ["prefs", "legacy", "__Host-sid", "__Secure-xs"])
        # Nameless /app cookies are absent on /apple.
        self.assertNotIn("bare_flag_v1", send["header"])
        self.assertNotIn("scoped=1", send["header"])
        # Strict/HttpOnly __Host-sid is visible on a same-site HTTP-api GET.
        self.assertIn("__Host-sid=h1", send["header"])

    def test_send_cross_site_top_level_get_ordering(self):
        send = self.results[16]
        # /app path cookies (length 4) sort before "/" path cookies; within
        # each group creation_time ascending; Strict __Host is blocked.
        self.assertEqual(
            send["header"],
            "bare_flag_v1; scoped=1; prefs=v2; legacy=v1; __Secure-xs=x1",
        )
        names = [c["name"] for c in send["cookies"]]
        self.assertEqual(names, ["", "scoped", "prefs", "legacy", "__Secure-xs"])
        nameless = send["cookies"][0]
        self.assertEqual(nameless, {"name": "", "value": "bare_flag_v1",
                                    "domain": "app.example.com", "path": "/app"})
        self.assertNotIn("__Host-sid", send["header"])

    def test_send_cross_site_post_non_top_level_only_none(self):
        send = self.results[17]
        self.assertEqual(send["header"], "__Secure-xs=x1")
        self.assertEqual([c["name"] for c in send["cookies"]], ["__Secure-xs"])

    def test_send_script_context_hides_httponly(self):
        send = self.results[18]
        self.assertEqual(
            send["header"],
            "bare_flag_v1; scoped=1; prefs=v2; legacy=v1; __Secure-xs=x1",
        )
        self.assertNotIn("__Host-sid", send["header"])
        self.assertEqual([c["name"] for c in send["cookies"]],
                         ["", "scoped", "prefs", "legacy", "__Secure-xs"])

    def test_snapshot_purge_and_audit_order(self):
        snap = self.results[20]
        self.assertEqual(snap["count"], 6)
        cookies = snap["cookies"]
        self.assertEqual(
            [(c["domain"], c["path"], c["name"]) for c in cookies],
            [
                ("192.168.1.10", "/", "ipok"),
                ("app.example.com", "/", "__Host-sid"),
                ("app.example.com", "/", "__Secure-xs"),
                ("app.example.com", "/app", ""),
                ("app.example.com", "/app", "scoped"),
                ("example.com", "/", "prefs"),
            ],
        )
        # legacy was deleted, all rejected cookies never entered the jar.
        names = {c["name"] for c in cookies}
        self.assertNotIn("legacy", names)
        self.assertNotIn("bad", names)
        self.assertNotIn("psl_leak", names)
        self.assertNotIn("trail", names)
        self.assertNotIn("ipbad", names)
        self.assertNotIn("badnone", names)
        # Full field set is emitted.
        self.assertEqual(
            set(cookies[0].keys()),
            {"name", "value", "domain", "host_only", "path", "secure",
             "http_only", "same_site", "persistent", "expiry_time",
             "creation_time"},
        )


class DateParsingTest(unittest.TestCase):
    def test_fixture_dates(self):
        self.assertEqual(parse_cookie_date("Mon, 01-Jan-35 00:00:00 GMT"),
                         2051222400)
        self.assertEqual(parse_cookie_date("Wed, 15-May-30 08:09:10 GMT"),
                         1905062950)

    def test_rfc1123_example(self):
        expected = calendar.timegm((2015, 10, 21, 7, 28, 0, 0, 0, 0))
        self.assertEqual(
            parse_cookie_date("Wed, 21 Oct 2015 07:28:00 GMT"), expected)

    def test_two_digit_year_window(self):
        def ts(year):
            return calendar.timegm((year, 1, 1, 0, 0, 0, 0, 0, 0))
        self.assertEqual(parse_cookie_date("01-Jan-00 00:00:00"), ts(2000))
        self.assertEqual(parse_cookie_date("01-Jan-69 00:00:00"), ts(2069))
        self.assertEqual(parse_cookie_date("01-Jan-70 00:00:00"), ts(1970))
        self.assertEqual(parse_cookie_date("01-Jan-99 00:00:00"), ts(1999))

    def test_four_digit_year_floor_1601(self):
        self.assertEqual(parse_cookie_date("01-Jan-1601 00:00:00"),
                         calendar.timegm((1601, 1, 1, 0, 0, 0, 0, 0, 0)))
        self.assertIsNone(parse_cookie_date("01-Jan-1600 00:00:00"))

    def test_case_insensitive_month_and_tz_token_ignored(self):
        self.assertEqual(
            parse_cookie_date("mon, 01-jan-35 00:00:00 gmt"), 2051222400)

    def test_invalid_dates_return_none(self):
        for bad in [
            None, "", "not a date", "Mon, 01-Jan-35",
            "Mon, 31-Feb-35 00:00:00 GMT",
            "Mon, 01-Jan-35 24:00:00 GMT",
            "Mon, 01-Jan-35 00:60:00 GMT",
            "Mon, 01-Xyz-35 00:00:00 GMT",
            "Mon, 01-Jan-35 00:00:60 GMT",
        ]:
            self.assertIsNone(parse_cookie_date(bad), msg=f"date={bad!r}")


class UrlValidationTest(unittest.TestCase):
    def test_valid_urls(self):
        self.assertEqual(
            parse_request_url("https://app.example.com/app/dashboard"),
            ("https", "app.example.com", "/app/dashboard", False))
        self.assertEqual(
            parse_request_url("http://localhost:8080/"),
            ("http", "localhost", "/", False))
        self.assertEqual(
            parse_request_url("https://192.168.1.10/status"),
            ("https", "192.168.1.10", "/status", True))
        self.assertEqual(
            parse_request_url("https://[2001:db8::1]/x"),
            ("https", "2001:db8::1", "/x", True))
        scheme, host, path, _ = parse_request_url("https://example.com")
        self.assertEqual((scheme, host, path), ("https", "example.com", "/"))
        self.assertTrue(is_ip_literal("127.0.0.1"))
        self.assertTrue(is_ip_literal("::1"))
        self.assertFalse(is_ip_literal("example.com"))
        self.assertTrue(is_valid_host("localhost"))
        self.assertTrue(is_valid_host("a-b.example.co.uk"))

    def test_invalid_urls_raise(self):
        for bad in [
            None, "", "ftp://example.com/", "https://",
            "https://example.com:70000/", "https://example.com:0/",
            "https://example.com:abc/", "https://exa mple.com/",
            "https://example.com/\n", "https://example.com/\x7f",
            "not a url at all",
        ]:
            with self.assertRaises(CookieError, msg=f"url={bad!r}"):
                parse_request_url(bad)


class PathDomainHelperTest(unittest.TestCase):
    def test_default_path_rfc514(self):
        self.assertEqual(default_path("/app/dashboard"), "/app")
        self.assertEqual(default_path("/v1/login"), "/v1")
        self.assertEqual(default_path("/login"), "/")
        self.assertEqual(default_path("/"), "/")
        self.assertEqual(default_path("/a/b/c"), "/a/b")
        self.assertEqual(default_path("/app/"), "/app")
        self.assertEqual(default_path(""), "/")
        self.assertEqual(default_path("relative"), "/")

    def test_path_matching_label_boundary(self):
        self.assertTrue(path_matches("/app/v2", "/app"))
        self.assertTrue(path_matches("/app", "/app"))
        self.assertFalse(path_matches("/apple", "/app"))
        self.assertFalse(path_matches("/application", "/app"))
        self.assertTrue(path_matches("/app/", "/app/"))
        self.assertTrue(path_matches("/anything", "/"))
        self.assertTrue(path_matches("/a/b", "/a/"))
        self.assertFalse(path_matches("/ab", "/a"))
        self.assertTrue(path_matches("/a", "/a"))

    def test_domain_matching_boundary_and_ip(self):
        self.assertTrue(domain_matches("app.example.com", "example.com", False))
        self.assertTrue(domain_matches("example.com", "example.com", False))
        # Label boundary: -example.com is not a suffix of example.com.
        self.assertFalse(domain_matches("evil-example.com", "example.com", False))
        self.assertTrue(domain_matches("app.example.com", "app.example.com", True))
        self.assertFalse(domain_matches("other.com", "app.example.com", True))
        # IP literals require exact equality even for non-host-only entries.
        self.assertTrue(domain_matches("192.168.1.10", "192.168.1.10", False))
        self.assertFalse(domain_matches("192.168.1.10", "168.1.10", False))
        # The raw matcher still sees the PSL suffix; PSL policy lives in parse.
        self.assertTrue(domain_matches("shop.co.uk", "co.uk", False))

    def test_normalize_suffixes(self):
        self.assertEqual(
            normalize_public_suffixes(["Co.UK", ".github.io", " .x"]),
            frozenset({"co.uk", "github.io", " .x"}))
        self.assertEqual(normalize_public_suffixes(None), frozenset())


class SetCookieParsingTest(unittest.TestCase):
    def test_nameless_cookie(self):
        cand = parse("bare_flag_v1; Path=/app")
        self.assertIsNotNone(cand)
        self.assertEqual(cand["name"], "")
        self.assertEqual(cand["value"], "bare_flag_v1")
        self.assertEqual(cand["path"], "/app")
        self.assertEqual(cand["domain"], "app.example.com")
        self.assertTrue(cand["host_only"])

    def test_nameless_default_path(self):
        cand = parse("tok123", url="https://h.example/a/b")
        self.assertEqual(cand["name"], "")
        self.assertEqual(cand["value"], "tok123")
        self.assertEqual(cand["path"], "/a")

    def test_nameless_prefix_value_rejected(self):
        self.assertIsNone(parse("__Host-evil; Secure; Path=/",
                                url="https://h.example/"))
        self.assertIsNone(parse("__Secure-x; Secure",
                                url="https://h.example/"))

    def test_empty_name_and_value_rejected(self):
        self.assertIsNone(parse("=v; Path=/"))
        self.assertIsNone(parse("a=; Path=/"))
        self.assertIsNone(parse("a="))
        self.assertIsNone(parse("; Path=/"))
        self.assertIsNone(parse("   "))

    def test_quotes_are_not_stripped(self):
        cand = parse('sid="abc123"; Path=/')
        self.assertEqual(cand["value"], '"abc123"')

    def test_ows_stripped_but_internal_tab_allowed(self):
        cand = parse("  sid = tok ; Path = / ")
        self.assertEqual(cand["name"], "sid")
        self.assertEqual(cand["value"], "tok")
        self.assertEqual(cand["path"], "/")
        tabbed = parse("a=b\tc; Path=/")
        self.assertIsNotNone(tabbed)
        self.assertEqual(tabbed["value"], "b\tc")

    def test_control_characters_rejected(self):
        for header in [
            "bad=1\x07; Path=/",
            "a=b\n; Path=/",
            "a=b\r; Path=/",
            "a=b\x00; Path=/",
            "a=b\x08; Path=/",
            "a=b\x1f; Path=/",
            "a=b\x7f; Path=/",
        ]:
            self.assertIsNone(parse(header), msg=f"header={header!r}")

    def test_length_limit(self):
        too_long = "a=" + "x" * 4097
        self.assertGreater(len(too_long.encode("utf-8")), 4096)
        self.assertIsNone(parse(too_long))
        boundary = "a=" + "x" * 4094  # exactly 4096 UTF-8 bytes
        self.assertEqual(len(boundary.encode("utf-8")), 4096)
        self.assertIsNotNone(parse(boundary))

    def test_max_age_precedence_and_validation(self):
        cand = parse("p=v; Expires=Wed, 15-May-30 08:09:10 GMT; Max-Age=600",
                     now=1700000001)
        self.assertTrue(cand["persistent"])
        self.assertEqual(cand["expiry_time"], 1700000601)

        zero = parse("a=1; Max-Age=0", now=1000)
        self.assertEqual(zero["expiry_time"], 1000)
        negative = parse("a=1; Max-Age=-5", now=1000)
        self.assertEqual(negative["expiry_time"], 995)
        leading_zero = parse("a=1; Max-Age=0600", now=0)
        self.assertEqual(leading_zero["expiry_time"], 600)

        for bad_maxage in ["invalid", "+600", "6.0", "6 00"]:
            cand = parse(f"a=1; Max-Age={bad_maxage}")
            self.assertFalse(cand["persistent"], msg=bad_maxage)
            self.assertIsNone(cand["expiry_time"])

        # Invalid Max-Age is ignored but a valid Expires still applies.
        cand = parse("legacy=v1; Expires=Wed, 15-May-30 08:09:10 GMT; "
                     "Max-Age=invalid; Path=/", now=1700000002)
        self.assertEqual(cand["expiry_time"], 1905062950)

        # Invalid Expires is ignored -> session cookie.
        cand = parse("a=1; Expires=not-a-date; Max-Age=bad")
        self.assertFalse(cand["persistent"])

    def test_repeated_attributes_last_valid_wins(self):
        # A later malformed Max-Age must not discard the earlier valid one.
        cand = parse("a=1; Max-Age=10; Max-Age=bad", now=1000)
        self.assertTrue(cand["persistent"])
        self.assertEqual(cand["expiry_time"], 1010)
        # The last valid occurrence is used when several are valid.
        cand = parse("a=1; Max-Age=10; Max-Age=20", now=1000)
        self.assertEqual(cand["expiry_time"], 1020)
        # Path last occurrence wins.
        cand = parse("a=1; Path=/a; Path=/b")
        self.assertEqual(cand["path"], "/b")
        # Case-insensitive attribute names.
        cand = parse("a=1; max-age=5; MAX-AGE=7", now=0)
        self.assertEqual(cand["expiry_time"], 7)

    def test_domain_canonicalization(self):
        cand = parse("a=1; Domain=.example.com; Path=/")
        self.assertEqual(cand["domain"], "example.com")
        self.assertFalse(cand["host_only"])

        self.assertIsNone(parse("a=1; Domain=..example.com"))
        self.assertIsNone(parse("a=1; Domain=example.com."))
        self.assertIsNone(parse("a=1; Domain=example..com"))
        self.assertIsNone(parse("a=1; Domain=other.com"))
        # Empty Domain attribute is ignored -> host-only request host.
        cand = parse("a=1; Domain=; Path=/")
        self.assertEqual(cand["domain"], "app.example.com")
        self.assertTrue(cand["host_only"])
        # Uppercase domain is lower-cased.
        cand = parse("a=1; Domain=.EXAMPLE.COM")
        self.assertEqual(cand["domain"], "example.com")

    def test_public_suffix_policy(self):
        suffixes = ["co.uk", "github.io"]
        self.assertIsNone(parse("a=1; Domain=co.uk",
                                url="https://shop.co.uk/cart", suffixes=suffixes))
        equal = parse("a=1; Domain=co.uk", url="https://co.uk/",
                      suffixes=suffixes)
        self.assertIsNotNone(equal)
        self.assertEqual(equal["domain"], "co.uk")
        self.assertTrue(equal["host_only"])

        self.assertIsNone(parse("a=1; Domain=github.io",
                                url="https://user.github.io/",
                                suffixes=["co.uk", "github.io"]))
        self.assertIsNotNone(parse("a=1; Domain=github.io",
                                   url="https://github.io/",
                                   suffixes=["co.uk", "github.io"]))

        # Single-label names are always public suffixes.
        self.assertIsNone(parse("a=1; Domain=com",
                                url="https://example.com/"))
        localhost = parse("a=1; Domain=localhost", url="https://localhost/")
        self.assertIsNotNone(localhost)
        self.assertTrue(localhost["host_only"])

    def test_ip_literal_domain_policy(self):
        ok = parse("ipok=1; Domain=192.168.1.10",
                   url="https://192.168.1.10/status")
        self.assertIsNotNone(ok)
        self.assertEqual(ok["domain"], "192.168.1.10")
        self.assertTrue(ok["host_only"])
        self.assertIsNone(parse("ipbad=1; Domain=168.1.10",
                                url="https://192.168.1.10/status"))
        v6 = parse("v6=1; Domain=2001:db8::1",
                  url="https://[2001:db8::1]/")
        self.assertIsNotNone(v6)
        self.assertTrue(v6["host_only"])
        self.assertIsNone(parse("v6=1; Domain=2001:db8::2",
                                url="https://[2001:db8::1]/"))

    def test_path_attribute_fallback(self):
        # Explicit absolute path is honoured even when it differs from default.
        cand = parse("a=1; Path=/api", url="https://h.example/")
        self.assertEqual(cand["path"], "/api")
        # Non-absolute / empty / missing Path falls back to default path.
        cand = parse("a=1; Path=relative", url="https://h.example/a/b")
        self.assertEqual(cand["path"], "/a")
        cand = parse("a=1; Path=", url="https://h.example/a/b")
        self.assertEqual(cand["path"], "/a")
        cand = parse("a=1", url="https://h.example/a/b")
        self.assertEqual(cand["path"], "/a")

    def test_security_prefixes(self):
        host_ok = parse("__Host-sid=h1; Secure; Path=/",
                        url="https://app.example.com/login")
        self.assertIsNotNone(host_ok)
        self.assertTrue(host_ok["secure"])

        self.assertIsNone(parse("__Host-sid=h1; Secure; Path=/app",
                                url="https://app.example.com/login"))
        self.assertIsNone(parse("__Host-sid=h1; Secure",
                                url="https://app.example.com/login"))
        self.assertIsNone(parse("__Host-sid=h1; Secure; Path=/; Domain=example.com",
                                url="https://app.example.com/login"))
        self.assertIsNone(parse("__Host-sid=h1; Path=/",
                                url="https://app.example.com/login"))
        self.assertIsNone(parse("__Host-sid=h1; Secure; Path=/",
                                url="http://app.example.com/login"))
        # Prefix matching is case-insensitive while the name is preserved.
        lower = parse("__host-sid=h1; secure; path=/",
                      url="https://app.example.com/")
        self.assertIsNotNone(lower)
        self.assertEqual(lower["name"], "__host-sid")

        secure_ok = parse("__Secure-xs=x1; Secure; SameSite=None; Path=/",
                          url="https://app.example.com/login")
        self.assertIsNotNone(secure_ok)
        self.assertIsNone(parse("__Secure-xs=x1; Path=/",
                                url="https://app.example.com/"))
        self.assertIsNone(parse("__Secure-xs=x1; Secure; Path=/",
                                url="http://app.example.com/"))

    def test_samesite_normalization_and_none_secure(self):
        self.assertEqual(parse("a=1; SameSite=Strict; Secure",
                               url="https://h.example/")["same_site"], "Strict")
        self.assertEqual(parse("a=1; samesite=lax",
                               url="https://h.example/")["same_site"], "Lax")
        self.assertEqual(parse("a=1; SameSite=None; Secure",
                               url="https://h.example/")["same_site"], "None")
        self.assertEqual(parse("a=1; SameSite=Whatever",
                               url="https://h.example/")["same_site"], "Lax")
        self.assertIsNone(parse("a=1; SameSite=None",
                                url="https://h.example/"))

    def test_attributes_case_insensitive_and_unknown_ignored(self):
        cand = parse("a=1; UNKNOWN=xyz; SECURE; HTTPONLY; SAMESITE=STRICT; "
                     "PATH=/x")
        self.assertTrue(cand["secure"])
        self.assertTrue(cand["http_only"])
        self.assertEqual(cand["same_site"], "Strict")
        self.assertEqual(cand["path"], "/x")


class CookieJarStateTest(unittest.TestCase):
    def setUp(self):
        self.jar = CookieJar(public_suffixes=["co.uk", "github.io"])
        self.https = "https://app.example.com/app/dashboard"

    def receive(self, header, url=None, now=1700000000, api="http"):
        return self.jar.receive(url or self.https, header, now, api=api)

    def send(self, url="https://app.example.com/app/v2", now=1700000030, **kw):
        return self.jar.send(url, now, **kw)

    def test_overwrite_preserves_creation_time_and_order(self):
        first = self.receive("a=1; Path=/", now=1000)
        self.assertEqual(first["cookie"]["creation_time"], 1000)
        second = self.receive("a=2; Path=/", now=2000)
        self.assertEqual(second["cookie"]["value"], "2")
        self.assertEqual(second["cookie"]["creation_time"], 1000)
        snap = self.jar.snapshot(3000)
        self.assertEqual(snap["cookies"][0]["creation_time"], 1000)

    def test_send_order_path_length_then_creation_then_seq(self):
        # Older creation time but shorter path sorts after the deeper path.
        self.receive("root=1; Path=/", now=100)
        self.receive("deep=1; Path=/app", now=200)
        out = self.send(url="https://app.example.com/app/v2", now=300)
        self.assertEqual([c["name"] for c in out["cookies"]], ["deep", "root"])

        # Equal creation timestamps tie-break on original insertion order.
        jar = CookieJar()
        jar.receive("https://h.example/", "b=2; Path=/", now=500)
        jar.receive("https://h.example/", "a=1; Path=/", now=500)
        out = jar.send("https://h.example/x", 600)
        self.assertEqual(out["header"], "b=2; a=1")

    def test_nameless_serialization(self):
        self.receive("bare_value; Path=/app")
        out = self.send(url="https://app.example.com/app/v2")
        self.assertEqual(out["header"], "bare_value")
        self.assertEqual(out["cookies"][0]["name"], "")

    def test_expired_receipt_deletes_existing(self):
        self.receive("a=1; Path=/", now=1000)
        out = self.receive("a=bye; Path=/; Max-Age=0", now=1000)
        self.assertFalse(out["stored"])
        self.assertTrue(out["deleted"])
        self.assertIsNone(out["cookie"])
        self.assertEqual(self.jar.snapshot(1001)["count"], 0)

    def test_expired_receipt_without_existing_entry(self):
        out = self.receive("ghost=x; Max-Age=0; Path=/", now=100)
        self.assertFalse(out["stored"])
        self.assertFalse(out["deleted"])

    def test_expired_cookies_filtered_and_purged(self):
        self.receive("a=1; Max-Age=10; Path=/", now=100)
        self.assertEqual(self.jar.send("https://app.example.com/", 109)["header"],
                         "a=1")
        self.assertEqual(self.jar.send("https://app.example.com/", 110)["header"],
                         "")
        snap = self.jar.snapshot(110)
        self.assertEqual(snap["count"], 0)

    def test_httponly_hidden_from_script(self):
        self.receive("s=secret; Path=/; HttpOnly")
        self.assertEqual(self.send(api="http")["header"], "s=secret")
        script = self.send(api="script")
        self.assertEqual(script["header"], "")
        self.assertEqual(script["cookies"], [])

    def test_script_cannot_create_httponly(self):
        out = self.jar.receive(self.https, "x=1; HttpOnly; Path=/",
                               1000, api="script")
        self.assertFalse(out["stored"])
        self.assertEqual(self.jar.snapshot(1000)["count"], 0)

    def test_script_cannot_overwrite_httponly(self):
        self.receive("h=1; HttpOnly; Path=/", now=1000)
        out = self.jar.receive(self.https, "h=2; Path=/", 2000, api="script")
        self.assertFalse(out["stored"])
        # Original HttpOnly value untouched and still visible to http api.
        self.assertEqual(self.send(now=2000)["header"], "h=1")

    def test_script_cannot_delete_httponly(self):
        self.receive("h=1; HttpOnly; Path=/", now=1000)
        out = self.jar.receive(self.https, "h=bye; Path=/; Max-Age=0",
                               2000, api="script")
        self.assertFalse(out["deleted"])
        self.assertEqual(self.jar.snapshot(2000)["count"], 1)

    def test_http_origin_secure_protection(self):
        http_url = "http://app.example.com/login"
        self.assertFalse(self.jar.receive(
            http_url, "s=1; Secure; Path=/", 1000)["stored"])

        self.jar.receive("https://app.example.com/login",
                         "s=1; Secure; Path=/", 1000)
        # Overwrite attempt over plain HTTP is refused.
        evil = self.jar.receive(http_url, "s=2; Path=/", 2000)
        self.assertFalse(evil["stored"])
        self.assertEqual(
            self.jar.send("https://app.example.com/", 2000)["header"], "s=1")
        # Deletion attempt over plain HTTP is refused.
        deleted = self.jar.receive(http_url, "s=bye; Path=/; Max-Age=0", 3000)
        self.assertFalse(deleted["deleted"])
        self.assertEqual(self.jar.snapshot(3000)["count"], 1)
        # Secure cookie is not sent over http even via the normal send path.
        self.assertEqual(
            self.jar.send("http://app.example.com/", 3000)["header"], "")

    def test_samesite_cross_site_matrix(self):
        self.jar.receive("https://h.example/",
                         "strict=1; SameSite=Strict; Path=/", 100)
        self.jar.receive("https://h.example/",
                         "lax=1; SameSite=Lax; Path=/", 100)
        self.jar.receive("https://h.example/",
                         "none=1; SameSite=None; Secure; Path=/", 100)
        url = "https://h.example/path"

        same = self.jar.send(url, 100, site_context="same-site",
                             method="GET", top_level=True)
        self.assertEqual({c["name"] for c in same["cookies"]},
                         {"strict", "lax", "none"})

        top_get = self.jar.send(url, 100, site_context="cross-site",
                                method="GET", top_level=True)
        self.assertEqual({c["name"] for c in top_get["cookies"]},
                         {"lax", "none"})

        top_head = self.jar.send(url, 100, site_context="cross-site",
                                 method="HEAD", top_level=True)
        self.assertEqual({c["name"] for c in top_head["cookies"]},
                         {"lax", "none"})

        post_top = self.jar.send(url, 100, site_context="cross-site",
                                 method="POST", top_level=True)
        self.assertEqual({c["name"] for c in post_top["cookies"]}, {"none"})

        get_embedded = self.jar.send(url, 100, site_context="cross-site",
                                     method="GET", top_level=False)
        self.assertEqual({c["name"] for c in get_embedded["cookies"]}, {"none"})

    def test_domain_boundary_and_public_suffix_in_jar(self):
        self.jar.receive("https://app.example.com/",
                         "d=1; Domain=example.com; Path=/", 100)
        self.assertEqual(
            self.jar.send("https://www.example.com/x", 100)["header"], "d=1")
        self.assertEqual(
            self.jar.send("https://evil-example.com/x", 100)["header"], "")
        # Configured PSL cookie could not have been stored in the first place.
        out = self.jar.receive("https://shop.co.uk/",
                               "leak=1; Domain=co.uk; Path=/", 100)
        self.assertFalse(out["stored"])


class CaseSchemaAndCliTest(unittest.TestCase):
    def test_valid_empty_operations(self):
        report = evaluate_case({"name": "empty", "operations": []})
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertEqual(report["name"], "empty")

    def test_invalid_cases_return_valid_false(self):
        bad_cases = [
            None,
            [],
            {"operations": "nope"},
            {"operations": [{"op": "frobnicate", "now": 1}]},
            {"operations": [{"op": "snapshot", "now": True}]},
            {"operations": [{"op": "snapshot", "now": -1}]},
            {"operations": [{"op": "snapshot", "now": 1.5}]},
            {"operations": [{"op": "snapshot", "now": "100"}]},
            {"operations": [{"op": "receive", "now": 1,
                             "url": "ftp://example.com/", "set_cookie": "a=b"}]},
            {"operations": [{"op": "receive", "now": 1, "url": "https://x/",
                             "set_cookie": "a=b", "api": "webdav"}]},
            {"operations": [{"op": "send", "now": 1, "url": "https://x/",
                             "site_context": "cross-origin"}]},
            {"operations": [{"op": "send", "now": 1, "url": "https://x/",
                             "top_level": "yes"}]},
            {"public_suffixes": "co.uk", "operations": []},
            {"public_suffixes": [1], "operations": []},
            {"operations": [{"op": "receive", "now": 1, "url": "https://x/"}]},
            {"operations": ["not-an-object"]},
            {"name": 123, "operations": []},
        ]
        for case in bad_cases:
            report = evaluate_case(case, default_name="default")
            self.assertFalse(report["valid"], msg=f"case={case!r}")
            self.assertTrue(report["error"], msg=f"case={case!r}")
            self.assertEqual(report["results"], [])

    def test_protocol_rejection_is_not_case_failure(self):
        report = evaluate_case({
            "name": "proto-reject",
            "operations": [{
                "op": "receive",
                "url": "https://app.example.com/",
                "now": 100,
                "set_cookie": "bad=1\x07; Path=/",
            }],
        })
        self.assertTrue(report["valid"], report.get("error"))
        self.assertEqual(report["results"][0]["stored"], False)

    def test_cli_runs_fixtures_and_exits_zero(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cookie_eval.main([str(FIXTURES / "basic_cookie.json"),
                                  str(FIXTURES / "security_jar.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual([r["name"] for r in reports],
                         ["basic_cookie", "security_jar"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_cli_no_args_exits_two(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cookie_eval.main([])
        self.assertEqual(rc, 2)

    def test_cli_missing_file_exits_one(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cookie_eval.main([str(FIXTURES / "does_not_exist.json")])
        self.assertEqual(rc, 1)
        report = json.loads(buf.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertIn("read error", report["error"])


if __name__ == "__main__":
    unittest.main()

