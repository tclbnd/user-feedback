"""Unit tests for strict Origin parsing, normalization and Vary ordering."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from corsgate.origin import (  # noqa: E402
    CorsError,
    canonical_header_name,
    is_same_origin,
    normalize_vary,
    parse_origin,
)


class ParseOriginValidTest(unittest.TestCase):
    def test_basic_dns_origin(self):
        r = parse_origin("https://app.example.com")
        self.assertTrue(r["valid"])
        self.assertFalse(r["is_null"])
        self.assertEqual(r["serialized"], "https://app.example.com")
        self.assertEqual(
            r["tuple"],
            {"scheme": "https", "host": "app.example.com", "port": None},
        )

    def test_scheme_and_host_lowercased(self):
        r = parse_origin("HTTPS://API.Example.COM")
        self.assertEqual(r["serialized"], "https://api.example.com")
        self.assertEqual(r["tuple"]["scheme"], "https")
        self.assertEqual(r["tuple"]["host"], "api.example.com")

    def test_explicit_non_default_port_preserved(self):
        r = parse_origin("http://example.com:8080")
        self.assertEqual(r["serialized"], "http://example.com:8080")
        self.assertEqual(r["tuple"]["port"], 8080)

    def test_default_ports_normalized_to_null(self):
        for raw, scheme in (
            ("http://example.com:80", "http"),
            ("https://example.com:443", "https"),
            ("ws://example.com:80", "ws"),
            ("wss://example.com:443", "wss"),
            ("HTTPS://API.Example.COM:443", "https"),
        ):
            with self.subTest(raw=raw):
                r = parse_origin(raw)
                self.assertTrue(r["valid"], raw)
                self.assertEqual(r["tuple"]["scheme"], scheme)
                self.assertIsNone(r["tuple"]["port"])
                self.assertEqual(r["serialized"], f"{scheme}://{r['tuple']['host']}")

    def test_default_port_equivalence(self):
        self.assertTrue(
            is_same_origin("HTTPS://API.Example.COM:443", "https://api.example.com")
        )
        self.assertTrue(is_same_origin("http://example.com:80", "http://example.com"))

    def test_ipv4_strict_quad(self):
        r = parse_origin("http://127.0.0.1:8080")
        self.assertTrue(r["valid"])
        self.assertEqual(r["serialized"], "http://127.0.0.1:8080")
        self.assertEqual(r["tuple"]["host"], "127.0.0.1")
        self.assertEqual(r["tuple"]["port"], 8080)

    def test_ipv4_canonicalizes_octets(self):
        r = parse_origin("http://1.2.3.4")
        self.assertEqual(r["serialized"], "http://1.2.3.4")

    def test_ipv6_compressed_canonical_form(self):
        r = parse_origin("http://[2001:0db8::0001]")
        self.assertTrue(r["valid"])
        self.assertEqual(r["serialized"], "http://[2001:db8::1]")
        self.assertEqual(r["tuple"]["host"], "[2001:db8::1]")
        self.assertIsNone(r["tuple"]["port"])

    def test_ipv6_default_port_stripped(self):
        r = parse_origin("http://[2001:0db8::0001]:80")
        self.assertEqual(r["serialized"], "http://[2001:db8::1]")
        self.assertIsNone(r["tuple"]["port"])

    def test_ipv6_explicit_port_kept(self):
        r = parse_origin("https://[2001:db8::1]:8443")
        self.assertEqual(r["serialized"], "https://[2001:db8::1]:8443")
        self.assertEqual(r["tuple"]["port"], 8443)

    def test_ipv6_equivalence(self):
        self.assertTrue(
            is_same_origin(
                "http://[2001:0db8::0001]:80", "http://[2001:db8::1]"
            )
        )

    def test_literal_null(self):
        r = parse_origin("null")
        self.assertTrue(r["valid"])
        self.assertTrue(r["is_null"])
        self.assertEqual(r["serialized"], "null")
        self.assertIsNone(r["tuple"])

    def test_custom_scheme_accepted(self):
        r = parse_origin("my-app+svc://host.example:9000")
        self.assertTrue(r["valid"])
        self.assertEqual(r["serialized"], "my-app+svc://host.example:9000")


class ParseOriginInvalidTest(unittest.TestCase):
    INVALID = [
        "https://app.example.com/",          # trailing slash / path
        "https://app.example.com/path",      # path
        "https://app.example.com?x=1",      # query
        "https://app.example.com#frag",     # fragment
        "https://user@app.example.com",     # userinfo
        "https://user:pass@app.example.com",
        " https://app.example.com",          # leading whitespace
        "https://app.example.com ",          # trailing whitespace
        "https://app.example.com\n",        # control char
        "https://app\nexample.com",
        "Null",                              # case-sensitive literal
        "NULL",
        "null/",
        "not-an-origin",
        "://example.com",
        "1https://example.com",             # scheme must start with letter
        "http://-bad.example.com",          # label leading hyphen
        "http://bad-.example.com",          # label trailing hyphen
        "http://example..com",              # empty label
        "http://example.com.",              # trailing dot / empty label
        "http://127.00.0.1",                # IPv4 leading zero
        "http://01.2.3.4",
        "http://256.1.1.1",                 # octet out of range
        "http://[2001:db8::1",              # missing bracket
        "http://[not-an-ipv6]",
        "http://[2001:db8::1]extra",        # junk after bracket
        "http://[2001:db8::1]:",            # empty port
        "http://[2001:db8::1]:abc",         # non-digit port
        "http://example.com:0",              # port out of range
        "http://example.com:65536",
        "http://example.com:0080",          # leading zero port
        "http://example.com:99999",
        "http://a b.example.com",           # space in host
        "https://exämple.com",              # non-ASCII host
        "http://example.com\t",
    ]

    def test_invalid_strings_return_invalid_dict(self):
        for raw in self.INVALID:
            with self.subTest(raw=raw):
                r = parse_origin(raw)
                self.assertFalse(r["valid"], f"expected invalid: {raw!r}")
                self.assertFalse(r["is_null"])
                self.assertIsNone(r["serialized"])
                self.assertIsNone(r["tuple"])

    def test_three_numeric_labels_are_dns_names(self):
        r = parse_origin("http://1.2.3")
        self.assertTrue(r["valid"])
        self.assertEqual(r["tuple"]["host"], "1.2.3")

    def test_non_string_raises_cors_error(self):
        with self.assertRaises(CorsError):
            parse_origin(None)
        with self.assertRaises(CorsError):
            parse_origin(123)


class SameOriginTest(unittest.TestCase):
    def test_identical_normalized(self):
        self.assertTrue(
            is_same_origin("https://a.example:443", "https://a.example")
        )

    def test_different_host(self):
        self.assertFalse(
            is_same_origin("https://a.example.com", "https://b.example.com")
        )

    def test_different_scheme(self):
        self.assertFalse(
            is_same_origin("http://a.example.com", "https://a.example.com")
        )

    def test_different_port(self):
        self.assertFalse(
            is_same_origin("https://a.example.com:8443", "https://a.example.com")
        )

    def test_two_null_origins_never_same(self):
        self.assertFalse(is_same_origin("null", "null"))

    def test_null_vs_concrete(self):
        self.assertFalse(is_same_origin("null", "https://example.com"))
        self.assertFalse(is_same_origin("https://example.com", "null"))

    def test_invalid_inputs(self):
        self.assertFalse(is_same_origin("https://example.com/", "https://example.com"))
        self.assertFalse(is_same_origin("garbage", "https://example.com"))


class VaryNormalizeTest(unittest.TestCase):
    def test_priority_order_and_title_case(self):
        vary = normalize_vary(
            [
                "accept-encoding",
                "Origin",
                "access-control-request-headers",
                "ACCESS-CONTROL-REQUEST-METHOD",
            ]
        )
        self.assertEqual(
            vary,
            [
                "Origin",
                "Access-Control-Request-Method",
                "Access-Control-Request-Headers",
                "Accept-Encoding",
            ],
        )

    def test_deduplicate_case_insensitive(self):
        vary = normalize_vary(["origin", "ORIGIN", "Origin"])
        self.assertEqual(vary, ["Origin"])

    def test_remaining_sorted_lowercase(self):
        vary = normalize_vary(["X-Foo", "accept-encoding", "x-bar", "Origin"])
        self.assertEqual(
            vary,
            ["Origin", "Accept-Encoding", "X-Bar", "X-Foo"],
        )

    def test_wildcard_collapses(self):
        self.assertEqual(normalize_vary(["Origin", "*", "Accept-Encoding"]), ["*"])
        self.assertEqual(normalize_vary(["*"]), ["*"])

    def test_empty(self):
        self.assertEqual(normalize_vary([]), [])
        self.assertEqual(normalize_vary(["  ", ""]), [])

    def test_canonical_header_name(self):
        self.assertEqual(canonical_header_name("x-request-id"), "X-Request-Id")
        self.assertEqual(canonical_header_name("ORIGIN"), "Origin")
        self.assertEqual(
            canonical_header_name("access-control-request-method"),
            "Access-Control-Request-Method",
        )


if __name__ == "__main__":
    unittest.main()
