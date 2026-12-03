"""Unit tests for the cspolicy W3C CSP3 evaluator."""
import json
import unittest
from pathlib import Path

from cspolicy import (
    CSPError,
    evaluate_case,
    evaluate_resource,
    parse_origin,
    parse_policies,
    parse_policy,
    parse_url,
    resolve_effective_directive,
    source_matches,
)

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "https://app.example.com"


def decide(decisions, rid):
    for d in decisions:
        if d["id"] == rid:
            return d
    raise AssertionError(f"missing decision for {rid!r}")


def run(policies, requests, origin=ORIGIN):
    return evaluate_resource(origin, policies, requests)["decisions"]


class BasicCSPolicyTest(unittest.TestCase):
    def test_basic_parse(self):
        case = json.loads((ROOT / "fixtures/basic_csp.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        pol = report["results"][0]["policies"][0]
        self.assertEqual(pol["directives"]["default-src"], ["'self'"])

    def test_basic_evaluate(self):
        case = json.loads((ROOT / "fixtures/basic_csp.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        decs = report["results"][1]["decisions"]
        self.assertTrue(decs[0]["allowed"])
        self.assertTrue(decs[1]["allowed"])
        self.assertFalse(decs[2]["allowed"])
        self.assertTrue(decs[2]["blocked"])


class StrictFixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        case = json.loads((ROOT / "fixtures/strict_csp3.json").read_text(encoding="utf-8"))
        cls.report = evaluate_case(case)

    def test_valid(self):
        self.assertTrue(self.report["valid"], self.report["error"])

    def test_parse_dedup_and_normalization(self):
        pols = self.report["results"][0]["policies"]
        self.assertEqual(len(pols), 2)
        # First SCRIPT-SRC wins; the duplicate is ignored.
        self.assertEqual(pols[0]["directives"]["script-src"], ["'self'"])
        # Host lowercased, path case preserved.
        self.assertEqual(pols[0]["directives"]["img-src"], ["https://cdn.example.com/Img/"])
        self.assertEqual(pols[1]["directives"]["default-src"], ["'none'"])

    def test_intersection(self):
        decs = self.report["results"][1]["decisions"]
        self.assertTrue(decide(decs, "both_ok")["allowed"])
        d = decide(decs, "second_blocks")
        self.assertTrue(d["blocked"])
        self.assertEqual(d["enforced_violations"], [1])

    def test_no_fallback_directives(self):
        decs = self.report["results"][1]["decisions"]
        for rid in ("base_no_fallback", "form_no_fallback", "anc_no_fallback"):
            d = decide(decs, rid)
            self.assertTrue(d["allowed"], rid)
            self.assertEqual(d["violations"], [])

    def test_source_matching(self):
        decs = self.report["results"][2]["decisions"]
        expected = {
            "self_upgrade": True,
            "bare_domain": False,
            "sub_slash": True,
            "exact_extra": False,
            "any_port": True,
            "wrong_port": False,
            "ws_upgrade": True,
            "none_exclusive": False,
            "star_no_data": False,
        }
        for rid, allowed in expected.items():
            self.assertEqual(decide(decs, rid)["allowed"], allowed, rid)

    def test_strict_dynamic(self):
        decs = self.report["results"][3]["decisions"]
        expected = {
            "sd_blocks_host": False,
            "sd_allows_dyn": True,
            "sd_allows_nonce": True,
            "sd_allows_hash": True,
            "sd_blocks_inline": False,
        }
        for rid, allowed in expected.items():
            self.assertEqual(decide(decs, rid)["allowed"], allowed, rid)
        d = decide(decs, "sd_blocks_host")
        self.assertTrue(d["violations"][0]["strict_dynamic_active"])

    def test_report_only_records_without_blocking(self):
        decs = self.report["results"][3]["decisions"]
        d = decide(decs, "ro_violation")
        self.assertTrue(d["allowed"])
        self.assertFalse(d["blocked"])
        self.assertEqual(d["enforced_violations"], [])
        self.assertEqual(d["report_only_violations"], [1])
        self.assertEqual(d["violations"][0]["disposition"], "report-only")


class ParseTest(unittest.TestCase):
    def test_comma_separated_string_expands(self):
        pols = parse_policies("default-src 'self', script-src 'none'")
        self.assertEqual(len(pols), 2)
        self.assertEqual(pols[0]["index"], 0)
        self.assertEqual(pols[1]["index"], 1)
        self.assertEqual(pols[1]["disposition"], "enforce")

    def test_array_entries_and_disposition(self):
        pols = parse_policies([
            "default-src 'self'",
            {"header": "img-src 'self', font-src 'self'", "disposition": "report-only"},
        ])
        self.assertEqual(len(pols), 3)
        self.assertEqual(pols[1]["disposition"], "report-only")
        self.assertEqual(pols[2]["disposition"], "report-only")
        self.assertEqual(pols[2]["directives"]["font-src"], ["'self'"])

    def test_blank_entries_ignored(self):
        pols = parse_policies(" , default-src 'self', ,")
        self.assertEqual(len(pols), 1)

    def test_directive_name_case_insensitive(self):
        d = parse_policy("SCRIPT-SRC 'self'; Default-Src 'none'")
        self.assertIn("script-src", d)
        self.assertIn("default-src", d)

    def test_duplicate_directive_first_wins(self):
        d = parse_policy("script-src 'self'; script-src https://evil.test")
        self.assertEqual(d["script-src"], ["'self'"])

    def test_source_normalization(self):
        d = parse_policy(
            "img-src HTTPS://CDN.Example.Com/Img/ 'SELF' 'Nonce-AbC+def=' "
            "'SHA256-7V6Igl78kAwCDPrKA2yl1sq4zWHW8UjPYq8fNJg+cQE=' Data:"
        )
        self.assertEqual(
            d["img-src"],
            [
                "https://cdn.example.com/Img/",
                "'self'",
                "'nonce-AbC+def='",
                "'sha256-7V6Igl78kAwCDPrKA2yl1sq4zWHW8UjPYq8fNJg+cQE='",
                "data:",
            ],
        )

    def test_invalid_disposition_rejected(self):
        with self.assertRaises(CSPError):
            parse_policies([{"header": "default-src 'self'", "disposition": "nope"}])

    def test_invalid_policy_spec_rejected(self):
        with self.assertRaises(CSPError):
            parse_policies(42)
        with self.assertRaises(CSPError):
            parse_policies([{"disposition": "enforce"}])


class OriginAndUrlTest(unittest.TestCase):
    def test_origin_default_port(self):
        o = parse_origin("https://app.example.com")
        self.assertEqual(o, {"scheme": "https", "host": "app.example.com", "port": 443})

    def test_origin_rejects_path_query_fragment(self):
        for bad in (
            "https://app.example.com/",
            "https://app.example.com/x",
            "https://app.example.com?q=1",
            "https://app.example.com#f",
            "ftp://app.example.com",
            "not-a-url",
            "https://app.example.com:0",
            "https://app.example.com:99999",
        ):
            with self.assertRaises(CSPError, msg=bad):
                parse_origin(bad)

    def test_rooted_path_resolves_against_origin(self):
        o = parse_origin("https://app.example.com")
        u = parse_url("/a/b.js?q=1#f", o)
        self.assertEqual(u["path"], "/a/b.js")
        self.assertEqual(u["host"], "app.example.com")

    def test_non_network_url(self):
        u = parse_url("data:font/woff2;base64,AAA")
        self.assertEqual(u["scheme"], "data")
        self.assertIsNone(u["host"])


class FallbackChainTest(unittest.TestCase):
    def test_script_elem_chain(self):
        dirs = {"script-src": ["'self'"], "default-src": ["'none'"]}
        self.assertEqual(resolve_effective_directive(dirs, "SCRIPT-SRC-ELEM"), "script-src")
        dirs = {"default-src": ["'none'"]}
        self.assertEqual(resolve_effective_directive(dirs, "script-src-elem"), "default-src")
        self.assertIsNone(resolve_effective_directive({}, "script-src-elem"))

    def test_worker_and_frame_chains(self):
        dirs = {"child-src": ["'self'"], "default-src": ["'none'"]}
        self.assertEqual(resolve_effective_directive(dirs, "worker-src"), "child-src")
        self.assertEqual(resolve_effective_directive(dirs, "frame-src"), "child-src")
        dirs = {"script-src": ["'self'"]}
        self.assertEqual(resolve_effective_directive(dirs, "worker-src"), "script-src")

    def test_no_fallback_exceptions(self):
        dirs = {"default-src": ["'none'"]}
        for d in ("base-uri", "form-action", "frame-ancestors"):
            self.assertIsNone(resolve_effective_directive(dirs, d))
        dirs = {"default-src": ["'none'"], "form-action": ["'self'"]}
        self.assertEqual(resolve_effective_directive(dirs, "form-action"), "form-action")

    def test_empty_source_list_blocks_all(self):
        decs = run("default-src 'self'; img-src", [
            {"id": "r", "directive": "img-src", "url": "https://app.example.com/a.png"},
        ])
        self.assertTrue(decs[0]["blocked"])
        self.assertEqual(decs[0]["violations"][0]["effective_directive"], "img-src")


class SourceMatchTest(unittest.TestCase):
    def setUp(self):
        self.origin = parse_origin("http://app.example.com")

    def match(self, expr, url):
        return source_matches(expr, parse_url(url, self.origin), self.origin)

    def test_none_never_matches(self):
        self.assertFalse(self.match("'none'", "http://app.example.com/"))

    def test_star_matches_network_only(self):
        self.assertTrue(self.match("*", "https://any.test/"))
        self.assertTrue(self.match("*", "wss://any.test/"))
        for url in ("data:text/plain,hi", "blob:https://x.test/1", "javascript:alert(1)"):
            self.assertFalse(self.match("*", url), url)

    def test_self_same_origin_and_upgrade(self):
        self.assertTrue(self.match("'self'", "http://app.example.com/a"))
        self.assertTrue(self.match("'self'", "https://app.example.com/a"))
        self.assertFalse(self.match("'self'", "http://other.example.com/"))
        self.assertFalse(self.match("'self'", "http://app.example.com:8080/"))

    def test_self_no_downgrade(self):
        origin = parse_origin("https://app.example.com")
        target = parse_url("http://app.example.com/a")
        self.assertFalse(source_matches("'self'", target, origin))

    def test_self_ws_upgrade(self):
        origin = parse_origin("ws://app.example.com")
        self.assertTrue(source_matches("'self'", parse_url("wss://app.example.com/x"), origin))
        self.assertFalse(source_matches("'self'", parse_url("http://app.example.com/x"), origin))

    def test_scheme_source_upgrade_only(self):
        self.assertTrue(self.match("http:", "https://any.test/"))
        self.assertTrue(self.match("ws:", "wss://any.test/"))
        origin = parse_origin("https://app.example.com")
        self.assertFalse(source_matches("https:", parse_url("http://any.test/"), origin))
        self.assertTrue(self.match("data:", "data:text/plain,hi"))

    def test_wildcard_host_excludes_bare_domain(self):
        self.assertTrue(self.match("https://*.example.com/", "https://a.example.com/"))
        self.assertTrue(self.match("https://*.example.com/", "https://a.b.example.com/"))
        self.assertFalse(self.match("https://*.example.com/", "https://example.com/"))

    def test_host_source_scheme_inherited_with_upgrade(self):
        self.assertTrue(self.match("cdn.example.com", "http://cdn.example.com/"))
        self.assertTrue(self.match("cdn.example.com", "https://cdn.example.com/"))
        origin = parse_origin("https://app.example.com")
        self.assertFalse(
            source_matches("cdn.example.com", parse_url("http://cdn.example.com/"), origin)
        )

    def test_ports(self):
        self.assertTrue(self.match("https://port.test:*", "https://port.test:8443/"))
        self.assertTrue(self.match("https://port.test:8443/", "https://port.test:8443/"))
        self.assertFalse(self.match("https://port.test:8443/", "https://port.test:9443/"))
        # Omitted port requires the target scheme's default port.
        self.assertTrue(self.match("https://port.test/", "https://port.test/"))
        self.assertFalse(self.match("https://port.test/", "https://port.test:8443/"))

    def test_paths(self):
        self.assertTrue(self.match("https://x.test/img/", "https://x.test/img/sub/a.png"))
        self.assertFalse(self.match("https://x.test/img/", "https://x.test/other/a.png"))
        self.assertFalse(self.match("https://x.test/logo.png", "https://x.test/logo.png/extra"))
        self.assertTrue(self.match("https://x.test/logo.png", "https://x.test/logo.png"))
        self.assertTrue(self.match("https://x.test", "https://x.test/any/path"))

    def test_path_case_sensitive(self):
        self.assertFalse(self.match("https://x.test/Img/", "https://x.test/img/a.png"))


class IntersectionTest(unittest.TestCase):
    POLICIES = [
        {"header": "script-src 'self' https://cdn.example.com", "disposition": "enforce"},
        {"header": "script-src 'self' https://cdn.example.com", "disposition": "report-only"},
        {"header": "script-src https://cdn.example.com", "disposition": "enforce"},
    ]

    def req(self, rid, url):
        return {"id": rid, "directive": "script-src", "url": url}

    def test_all_violations_collected_in_order(self):
        decs = run(self.POLICIES, [self.req("r", "https://evil.test/x.js")])
        d = decs[0]
        self.assertTrue(d["blocked"])
        self.assertEqual(d["enforced_violations"], [0, 2])
        self.assertEqual(d["report_only_violations"], [1])
        self.assertEqual([v["policy_index"] for v in d["violations"]], [0, 1, 2])

    def test_single_enforce_violation_blocks(self):
        decs = run(self.POLICIES, [self.req("r", "https://app.example.com/x.js")])
        d = decs[0]
        self.assertTrue(d["blocked"])
        self.assertEqual(d["enforced_violations"], [2])
        self.assertEqual(d["report_only_violations"], [])

    def test_report_only_never_blocks(self):
        decs = run(
            [{"header": "script-src 'none'", "disposition": "report-only"}],
            [self.req("r", "https://evil.test/x.js")],
        )
        d = decs[0]
        self.assertTrue(d["allowed"])
        self.assertFalse(d["blocked"])
        self.assertEqual(d["report_only_violations"], [0])

    def test_intersection_allows_only_common_sources(self):
        decs = run(self.POLICIES, [self.req("r", "https://cdn.example.com/x.js")])
        self.assertTrue(decs[0]["allowed"])
        self.assertEqual(decs[0]["violations"], [])


class StrictDynamicTest(unittest.TestCase):
    POLICY = (
        "script-src 'nonce-GoodNonce' "
        "'sha256-7V6Igl78kAwCDPrKA2yl1sq4zWHW8UjPYq8fNJg+cQE=' "
        "'strict-dynamic' 'unsafe-inline' 'self' https://cdn.example.com"
    )

    def run_one(self, req):
        return run(self.POLICY, [req])[0]

    def test_host_self_and_unsafe_inline_ignored(self):
        d = self.run_one({"id": "r", "directive": "script-src-elem",
                          "url": "https://cdn.example.com/a.js"})
        self.assertTrue(d["blocked"])
        self.assertTrue(d["violations"][0]["strict_dynamic_active"])
        d = self.run_one({"id": "r", "directive": "script-src",
                          "url": "https://app.example.com/a.js"})
        self.assertTrue(d["blocked"])
        d = self.run_one({"id": "r", "directive": "script-src", "inline": True})
        self.assertTrue(d["blocked"])

    def test_dynamic_insertion_allowed(self):
        d = self.run_one({"id": "r", "directive": "script-src-elem",
                          "url": "https://third.test/dyn.js", "parser_inserted": False})
        self.assertTrue(d["allowed"])

    def test_nonce_allowed(self):
        d = self.run_one({"id": "r", "directive": "script-src-elem",
                          "url": "https://third.test/n.js", "nonce": "GoodNonce"})
        self.assertTrue(d["allowed"])

    def test_content_hash_allowed(self):
        d = self.run_one({"id": "r", "directive": "script-src-elem",
                          "inline": True, "content": "window.boot()"})
        self.assertTrue(d["allowed"])

    def test_explicit_hashes_allowed(self):
        d = self.run_one({"id": "r", "directive": "script-src-elem", "inline": True,
                          "hashes": ["sha256-7V6Igl78kAwCDPrKA2yl1sq4zWHW8UjPYq8fNJg+cQE="]})
        self.assertTrue(d["allowed"])

    def test_not_active_for_attr_or_other_directives(self):
        # script-src-attr is not a strict-dynamic directive: host sources live.
        d = run(self.POLICY, [
            {"id": "r", "directive": "script-src-attr", "url": "https://cdn.example.com/a.js"},
        ])[0]
        self.assertTrue(d["allowed"])

    def test_none_disables_strict_dynamic(self):
        decs = run("script-src 'strict-dynamic' 'none' https://cdn.example.com", [
            {"id": "r", "directive": "script-src", "url": "https://cdn.example.com/a.js",
             "parser_inserted": False},
        ])
        d = decs[0]
        self.assertTrue(d["blocked"])
        self.assertFalse(d["violations"][0]["strict_dynamic_active"])


class InlineTest(unittest.TestCase):
    def test_unsafe_inline_allows(self):
        d = run("script-src 'unsafe-inline'", [
            {"id": "r", "directive": "script-src", "inline": True},
        ])[0]
        self.assertTrue(d["allowed"])

    def test_nonce_token_disables_unsafe_inline(self):
        d = run("script-src 'unsafe-inline' 'nonce-Xyz123'", [
            {"id": "r", "directive": "script-src", "inline": True},
        ])[0]
        self.assertTrue(d["blocked"])

    def test_hash_token_disables_unsafe_inline(self):
        d = run("script-src 'unsafe-inline' 'sha512-AbC123'", [
            {"id": "r", "directive": "script-src", "inline": True},
        ])[0]
        self.assertTrue(d["blocked"])

    def test_inline_nonce_match(self):
        d = run("script-src 'nonce-Xyz123'", [
            {"id": "r", "directive": "script-src", "inline": True, "nonce": "Xyz123"},
        ])[0]
        self.assertTrue(d["allowed"])

    def test_none_is_exclusive(self):
        d = run("object-src 'none' https://allowed.test", [
            {"id": "r", "directive": "object-src", "url": "https://allowed.test/a.swf"},
        ])[0]
        self.assertTrue(d["blocked"])


class ValidationTest(unittest.TestCase):
    def base(self, **req):
        r = {"id": "r", "directive": "script-src", "url": "https://x.test/a.js"}
        r.update(req)
        return r

    def test_unknown_directive(self):
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(directive="bogus-src")])

    def test_duplicate_request_id(self):
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(), self.base()])

    def test_url_required_unless_inline(self):
        with self.assertRaises(CSPError):
            run("default-src 'self'", [{"id": "r", "directive": "script-src"}])

    def test_strict_bool_flags(self):
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(inline=1)])
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(parser_inserted="no")])

    def test_bad_nonce_hashes_content_types(self):
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(nonce=5)])
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(hashes="sha256-x")])
        with self.assertRaises(CSPError):
            run("default-src 'self'", [self.base(content=b"x")])

    def test_invalid_case_report(self):
        rep = evaluate_case({"operations": [{"op": "teleport"}]})
        self.assertFalse(rep["valid"])
        self.assertIn("unsupported op", rep["error"])
        rep = evaluate_case({"operations": [{"op": "evaluate", "document_origin": "bad",
                                             "policies": "x", "requests": [{"id": "r"}]}]})
        self.assertFalse(rep["valid"])


if __name__ == "__main__":
    unittest.main()

