"""Unit tests for the fwdchain proxy chain resolver."""
import json
import unittest
from pathlib import Path

from fwdchain import (
    ForwardError,
    SchemaError,
    evaluate_case,
    parse_forwarded,
    parse_node,
    parse_peer,
    parse_xff,
    resolve_chain,
    validate_host,
    validate_proto,
)

ROOT = Path(__file__).resolve().parent.parent
TRUSTED_V4 = ["10.0.0.0/8"]
TRUSTED_V6 = ["2001:db8:1::/48"]


def resolve(peer, headers, trusted, **kwargs):
    return resolve_chain(peer, headers, trusted, **kwargs)


def err_code(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ForwardError as exc:
        return exc.code
    raise AssertionError("ForwardError not raised")


class BasicFwdchainTest(unittest.TestCase):
    def test_basic_forwarded_single_hop(self):
        case = json.loads((ROOT / "fixtures/basic_chain.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["source"], "forwarded")
        self.assertEqual(r0["client_ip"], "198.51.100.17")
        self.assertEqual(r0["proto"], "https")
        self.assertEqual(r0["host"], "api.example.com")

    def test_basic_xff_fallback(self):
        case = json.loads((ROOT / "fixtures/basic_chain.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["source"], "x-forwarded")
        self.assertEqual(r1["client_ip"], "203.0.113.42")
        self.assertEqual(r1["trusted_hops"], 1)


class NodeParsingTest(unittest.TestCase):
    def test_ipv4_forms(self):
        self.assertEqual(parse_node("192.0.2.10")["kind"], "ipv4")
        node = parse_node("192.0.2.10:8080", was_quoted=True)
        self.assertEqual(node["ip"], "192.0.2.10")
        self.assertEqual(node["port"], 8080)
        self.assertEqual(node["identifier"], "192.0.2.10:8080")

    def test_ipv6_normalization_and_ports(self):
        node = parse_node("[2001:0DB8:0000::0001]", was_quoted=True)
        self.assertEqual(node["kind"], "ipv6")
        self.assertEqual(node["ip"], "2001:db8::1")
        self.assertIsNone(node["port"])
        with_port = parse_node("[2001:db8::1]:4711", was_quoted=True)
        self.assertEqual(with_port["port"], 4711)
        self.assertEqual(with_port["identifier"], "[2001:db8::1]:4711")

    def test_unknown_and_obfuscated(self):
        self.assertEqual(parse_node("UNKNOWN")["identifier"], "unknown")
        self.assertEqual(parse_node("unknown")["kind"], "unknown")
        obf = parse_node("_edge-1.0")
        self.assertEqual(obf["kind"], "obfuscated")
        self.assertIsNone(obf["ip"])
        obf_port = parse_node("_edge1:443", was_quoted=True)
        self.assertEqual(obf_port["port"], 443)
        obf_obfport = parse_node("_gw:_port1", was_quoted=True)
        self.assertEqual(obf_obfport["port"], "_port1")

    def test_forwarded_requires_quoting(self):
        # Default signature: was_quoted=True, in_forwarded=True.
        self.assertEqual(
            err_code(parse_node, "192.0.2.10:80", False, True), "MALFORMED_NODE")
        self.assertEqual(
            err_code(parse_node, "[2001:db8::1]", False, True), "MALFORMED_NODE")
        # The same values parse fine once properly quoted / outside Forwarded.
        self.assertEqual(
            parse_node("192.0.2.10:80", was_quoted=True)["port"], 80)
        self.assertEqual(
            parse_node("192.0.2.10:80", in_forwarded=False)["kind"], "ipv4")

    def test_malformed_ips(self):
        self.assertEqual(err_code(parse_node, "999.0.0.1"), "INVALID_IP")
        self.assertEqual(err_code(parse_node, "10.0.0.01"), "INVALID_IP")
        self.assertEqual(
            err_code(parse_node, "[2001:db8:::1]", True, True), "INVALID_IP")
        self.assertEqual(
            err_code(parse_node, "[not-an-ip]", True, True), "INVALID_IP")

    def test_port_limits(self):
        self.assertEqual(
            err_code(parse_node, "10.0.0.1:0", True, True), "MALFORMED_NODE")
        self.assertEqual(
            err_code(parse_node, "10.0.0.1:65536", True, True), "MALFORMED_NODE")
        self.assertEqual(
            err_code(parse_node, "10.0.0.1:080", True, True), "MALFORMED_NODE")
        self.assertEqual(
            err_code(parse_node, "10.0.0.1:abc", True, True), "MALFORMED_NODE")
        self.assertEqual(
            err_code(parse_node, "unknown:80", True, True), "MALFORMED_NODE")

    def test_peer_parsing(self):
        self.assertEqual(parse_peer("198.51.100.5:1234")["port"], 1234)
        self.assertEqual(parse_peer("[2001:db8::10]:443")["ip"], "2001:db8::10")
        self.assertEqual(parse_peer("2001:db8::10")["kind"], "ipv6")
        self.assertEqual(err_code(parse_peer, "garbage"), "INVALID_PEER")
        self.assertEqual(err_code(parse_peer, "10.0.0.01:80"), "INVALID_PEER")


class ProtoHostTest(unittest.TestCase):
    def test_proto_normalization(self):
        self.assertEqual(validate_proto("HTTPS"), "https")
        self.assertEqual(validate_proto(" http "), "http")
        self.assertEqual(err_code(validate_proto, "ftp"), "INVALID_PROTO")

    def test_host_hostname(self):
        self.assertEqual(validate_host("Api.Example.COM"), "api.example.com")
        self.assertEqual(validate_host("api.example.com:8443"), "api.example.com:8443")
        self.assertEqual(err_code(validate_host, "bad label.example"), "INVALID_HOST")
        self.assertEqual(err_code(validate_host, "-lead.example.com"), "INVALID_HOST")
        self.assertEqual(err_code(validate_host, "example.123"), "INVALID_HOST")

    def test_host_ip_and_ports(self):
        self.assertEqual(validate_host("10.0.0.1:8080"), "10.0.0.1:8080")
        self.assertEqual(validate_host("[2001:DB8::1]:443"), "[2001:db8::1]:443")
        self.assertEqual(err_code(validate_host, "api.example.com:080"), "INVALID_HOST")
        self.assertEqual(err_code(validate_host, "api.example.com:99999"), "INVALID_HOST")
        self.assertEqual(err_code(validate_host, "[2001:db8:::1]"), "INVALID_HOST")


class ForwardedLexingTest(unittest.TestCase):
    def test_quoted_comma_semicolon_and_escapes(self):
        # The comma and semicolon inside the quoted note must not split the
        # element or start a parameter.
        chain = parse_forwarded([
            'note="edge,1;zone=a";FOR=198.51.100.1;PROTO=HTTPS',
            'for="10.0.0.2";host="api.example.com"',
        ])
        self.assertEqual(len(chain), 2)
        self.assertEqual(chain[0]["for"]["ip"], "198.51.100.1")
        self.assertEqual(chain[0]["proto"], "https")
        self.assertEqual(chain[1]["for"]["ip"], "10.0.0.2")
        self.assertEqual(chain[1]["host"], "api.example.com")
        # Backslash escapes are resolved lexically; an escaped quote inside a
        # host value survives the lexer but fails hostname validation.
        self.assertEqual(
            err_code(parse_forwarded, ['for=10.0.0.2;host="a\\"b.example"']),
            "INVALID_HOST",
        )

    def test_multi_header_merge_order(self):
        chain = parse_forwarded(["for=1.1.1.1", "for=2.2.2.2, for=3.3.3.3"])
        self.assertEqual([e["for"]["ip"] for e in chain],
                         ["1.1.1.1", "2.2.2.2", "3.3.3.3"])

    def test_duplicate_parameter_case_insensitive(self):
        self.assertEqual(
            err_code(parse_forwarded, ["for=1.1.1.1;For=2.2.2.2"]),
            "DUPLICATE_PARAM",
        )
        self.assertEqual(
            err_code(parse_forwarded, ["proto=http;PROTO=https"]),
            "DUPLICATE_PARAM",
        )

    def test_malformed_lexing(self):
        self.assertEqual(err_code(parse_forwarded, ['for="1.1.1.1']), "MALFORMED_FORWARDED")
        self.assertEqual(err_code(parse_forwarded, ["for=1.1.1.1,"]), "MALFORMED_FORWARDED")
        self.assertEqual(err_code(parse_forwarded, ["for"]), "MALFORMED_FORWARDED")
        self.assertEqual(err_code(parse_forwarded, ['for=1.1.1.1 junk']), "MALFORMED_FORWARDED")
        self.assertEqual(err_code(parse_forwarded, [""]), "MALFORMED_FORWARDED")
        self.assertEqual(err_code(parse_forwarded, ['for=1.1.1.1;']), "MALFORMED_FORWARDED")

    def test_extension_parameters_tolerated(self):
        chain = parse_forwarded(['for=1.1.1.1;note=ignored;zone="z1"'])
        self.assertEqual(chain[0]["for"]["ip"], "1.1.1.1")

    def test_unquoted_colon_node_rejected(self):
        # The tokenizer stops the token at ':' and sees trailing junk, so the
        # lexical layer rejects these before node parsing ever runs.
        self.assertEqual(
            err_code(parse_forwarded, ["for=2001:db8::1"]), "MALFORMED_FORWARDED")
        self.assertEqual(
            err_code(parse_forwarded, ["for=10.0.0.1:80"]), "MALFORMED_FORWARDED")
        # parse_node itself still enforces the quoting requirement.
        self.assertEqual(
            err_code(parse_node, "10.0.0.1:80", False, True), "MALFORMED_NODE")


class XffParsingTest(unittest.TestCase):
    def test_split_and_forms(self):
        nodes = parse_xff(["8.8.8.8, 10.0.0.2", "[2001:db8::1]:555"])
        self.assertEqual(nodes[0]["ip"], "8.8.8.8")
        self.assertEqual(nodes[1]["kind"], "ipv4")
        self.assertEqual(nodes[2]["ip"], "2001:db8::1")
        self.assertEqual(nodes[2]["port"], 555)

    def test_empty_and_bad_entries(self):
        self.assertEqual(err_code(parse_xff, ["1.1.1.1, ,2.2.2.2"]), "INVALID_IP")
        self.assertEqual(err_code(parse_xff, ["999.1.1.1"]), "INVALID_IP")
        self.assertEqual(err_code(parse_xff, ["unknown, 10.0.0.2"]), "INVALID_IP")
        self.assertEqual(err_code(parse_xff, ["_secret, 10.0.0.2"]), "INVALID_IP")

    def test_bare_ipv6_allowed(self):
        node = parse_node("2001:db8::10", in_forwarded=False)
        self.assertEqual(node["kind"], "ipv6")
        self.assertEqual(node["ip"], "2001:db8::10")
        self.assertEqual(parse_xff(["2001:db8::10"])[0]["ip"], "2001:db8::10")


class ChainResolutionTest(unittest.TestCase):
    def test_untrusted_peer_ignores_forwarding_headers(self):
        res = resolve("198.51.100.5:1234",
                      {"Forwarded": "for=1.2.3.4", "X-Forwarded-For": "5.6.7.8"},
                      TRUSTED_V4)
        self.assertEqual(res["source"], "peer")
        self.assertEqual(res["client_ip"], "198.51.100.5")
        self.assertEqual(res["trusted_hops"], 0)
        self.assertEqual(res["stripped_proxies"], [])

    def test_right_to_left_stripping_stops_at_untrusted(self):
        res = resolve("10.0.0.5",
                      {"X-Forwarded-For": "8.8.8.8, 203.0.113.9, 10.0.0.2"},
                      TRUSTED_V4)
        self.assertEqual(res["client_ip"], "203.0.113.9")
        self.assertEqual(res["trusted_hops"], 2)
        self.assertEqual(res["stripped_proxies"], ["10.0.0.5", "10.0.0.2"])

    def test_all_trusted_keeps_leftmost_source(self):
        res = resolve("10.0.0.5",
                      {"X-Forwarded-For": "10.0.0.9, 10.0.0.2"},
                      TRUSTED_V4)
        self.assertEqual(res["client_ip"], "10.0.0.9")
        self.assertEqual(res["trusted_hops"], 2)

    def test_unknown_and_obfuscated_stop_stripping(self):
        res = resolve(
            "10.0.0.5",
            {"Forwarded": ['for="_secret";by=unknown', "for=10.0.0.2"]},
            TRUSTED_V4,
        )
        # Two elements: left for=_secret, right for=10.0.0.2 (trusted).
        self.assertEqual(res["client_kind"], "obfuscated")
        self.assertEqual(res["client_identifier"], "_secret")
        self.assertEqual(res["trusted_hops"], 2)
        self.assertEqual(res["stripped_proxies"], ["10.0.0.5", "10.0.0.2"])

    def test_unknown_node_stops_stripping(self):
        res = resolve(
            "10.0.0.5",
            {"Forwarded": ["for=unknown", "for=10.0.0.2"]},
            TRUSTED_V4,
        )
        self.assertEqual(res["client_kind"], "unknown")
        self.assertIsNone(res["client_ip"])
        self.assertEqual(res["trusted_hops"], 2)

    def test_too_many_hops(self):
        headers = {"X-Forwarded-For": "1.1.1.1, 2.2.2.2, 3.3.3.3"}
        try:
            resolve("10.0.0.5", headers, TRUSTED_V4, max_hops=2)
        except ForwardError as exc:
            self.assertEqual(exc.code, "TOO_MANY_HOPS")
        else:
            self.fail("TOO_MANY_HOPS not raised")

    def test_missing_for(self):
        try:
            resolve("10.0.0.5", {"Forwarded": "by=10.0.0.9;proto=https"}, TRUSTED_V4)
        except ForwardError as exc:
            self.assertEqual(exc.code, "MISSING_FOR")
        else:
            self.fail("MISSING_FOR not raised")

    def test_xff_per_hop_proto_host_alignment(self):
        res = resolve(
            "10.0.0.5",
            {
                "X-Forwarded-For": "8.8.8.8, 203.0.113.9, 10.0.0.2",
                "X-Forwarded-Proto": "http, https, http",
                "X-Forwarded-Host": "evil.test, real.example.com, internal.svc",
            },
            TRUSTED_V4,
        )
        self.assertEqual(res["client_ip"], "203.0.113.9")
        self.assertEqual(res["proto"], "https")
        self.assertEqual(res["host"], "real.example.com")

    def test_ipv6_chain(self):
        res = resolve(
            "[2001:db8:1::10]:443",
            {"Forwarded": ['FOR="[2001:0db8::1]:4711";PROTO=HTTPS',
                           'for="[2001:db8:1::2]"']},
            TRUSTED_V6,
        )
        self.assertEqual(res["client_ip"], "2001:db8::1")
        self.assertEqual(res["client_port"], 4711)
        self.assertEqual(res["trusted_hops"], 2)
        self.assertEqual(res["peer_ip"], "2001:db8:1::10")

    def test_no_headers_resolves_to_peer(self):
        res = resolve("10.0.0.5", {}, TRUSTED_V4)
        self.assertEqual(res["source"], "peer")
        self.assertEqual(res["client_ip"], "10.0.0.5")


class PolicyTest(unittest.TestCase):
    def test_prefer_forwarded_over_xff(self):
        res = resolve("10.0.0.5",
                      {"Forwarded": "for=1.1.1.1", "X-Forwarded-For": "2.2.2.2"},
                      TRUSTED_V4)
        self.assertEqual(res["source"], "forwarded")
        self.assertEqual(res["client_ip"], "1.1.1.1")

    def test_forwarded_only_ignores_xff(self):
        res = resolve("10.0.0.5",
                      {"X-Forwarded-For": "2.2.2.2"},
                      TRUSTED_V4, header_policy="forwarded_only")
        self.assertEqual(res["source"], "peer")

    def test_strict_no_conflict_accepts_agreement(self):
        res = resolve(
            "10.0.0.5",
            {"Forwarded": "for=1.1.1.1;proto=https",
             "X-Forwarded-For": "1.1.1.1",
             "X-Forwarded-Proto": "https"},
            TRUSTED_V4, header_policy="strict_no_conflict",
        )
        self.assertTrue(res["client_ip"] == "1.1.1.1")

    def test_strict_no_conflict_rejects_ip_mismatch(self):
        try:
            resolve("10.0.0.5",
                    {"Forwarded": "for=1.1.1.1", "X-Forwarded-For": "2.2.2.2"},
                    TRUSTED_V4, header_policy="strict_no_conflict")
        except ForwardError as exc:
            self.assertEqual(exc.code, "HEADER_CONFLICT")
        else:
            self.fail("HEADER_CONFLICT not raised")

    def test_strict_no_conflict_rejects_proto_mismatch(self):
        try:
            resolve("10.0.0.5",
                    {"Forwarded": "for=1.1.1.1;proto=http",
                     "X-Forwarded-For": "1.1.1.1",
                     "X-Forwarded-Proto": "https"},
                    TRUSTED_V4, header_policy="strict_no_conflict")
        except ForwardError as exc:
            self.assertEqual(exc.code, "HEADER_CONFLICT")
        else:
            self.fail("HEADER_CONFLICT not raised")

    def test_strict_conflict_skipped_when_peer_untrusted(self):
        res = resolve("198.51.100.5",
                      {"Forwarded": "for=1.1.1.1", "X-Forwarded-For": "2.2.2.2"},
                      TRUSTED_V4, header_policy="strict_no_conflict")
        self.assertEqual(res["source"], "peer")


class SchemaValidationTest(unittest.TestCase):
    def _case(self, **overrides):
        op = {
            "op": "resolve",
            "peer": "10.0.0.5",
            "headers": {"X-Forwarded-For": "1.1.1.1"},
            "trusted_proxies": TRUSTED_V4,
        }
        op.update(overrides)
        return {"name": "schema", "operations": [op]}

    def test_valid_case_passes(self):
        report = evaluate_case(self._case())
        self.assertTrue(report["valid"])

    def test_invalid_shapes(self):
        self.assertFalse(evaluate_case({"operations": []})["valid"])
        self.assertFalse(evaluate_case({"operations": "nope"})["valid"])
        self.assertFalse(evaluate_case("nope")["valid"])
        self.assertFalse(evaluate_case(self._case(peer=5))["valid"])
        self.assertFalse(evaluate_case(self._case(headers=[]))["valid"])
        self.assertFalse(evaluate_case(self._case(trusted_proxies=["not-a-cidr"]))["valid"])
        self.assertFalse(evaluate_case(self._case(header_policy="nope"))["valid"])
        self.assertFalse(evaluate_case(self._case(max_hops=0))["valid"])
        self.assertFalse(evaluate_case(self._case(max_hops=True))["valid"])
        self.assertFalse(evaluate_case(self._case(op="other"))["valid"])

    def test_case_insensitive_header_collision(self):
        report = evaluate_case(self._case(headers={"xff": "1.1.1.1", "XFF": "2.2.2.2"}))
        self.assertFalse(report["valid"])

    def test_non_string_header_values_rejected(self):
        report = evaluate_case(self._case(headers={"X-Forwarded-For": 5}))
        self.assertFalse(report["valid"])

    def test_direct_schema_error_from_resolve(self):
        with self.assertRaises(SchemaError):
            resolve_chain("10.0.0.5", {}, TRUSTED_V4, max_hops=0)


class FixtureContractTest(unittest.TestCase):
    def test_strict_fixture_error_codes(self):
        case = json.loads((ROOT / "fixtures/strict_rfc7239.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        results = report["results"]
        ok_flags = [r["ok"] for r in results]
        self.assertEqual(ok_flags, [True, True, True, True, True,
                                    False, False, False, False, False])
        codes = [r["error_code"] for r in results[5:]]
        self.assertEqual(codes, [
            "DUPLICATE_PARAM", "HEADER_CONFLICT", "INVALID_PROTO",
            "INVALID_HOST", "TOO_MANY_HOPS",
        ])
        # First case: IPv6 compression, multi-header merge and nearest attrs.
        first = results[0]
        self.assertEqual(first["client_ip"], "2001:db8::1")
        self.assertEqual(first["client_port"], 4711)
        self.assertEqual(first["host"], "api.example.com:8443")
        self.assertEqual(first["trusted_hops"], 2)
        # Obfuscated client keeps identifier but has no IP.
        self.assertIsNone(results[4]["client_ip"])
        self.assertEqual(results[4]["client_kind"], "obfuscated")

    def test_basic_fixture_matches_output_contract(self):
        case = json.loads((ROOT / "fixtures/basic_chain.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        r0 = report["results"][0]
        self.assertEqual(r0["stripped_proxies"], ["10.0.0.5"])
        self.assertEqual(r0["chain"][0]["for"]["identifier"], "198.51.100.17")
        self.assertIsNone(r0["chain"][0]["by"])


if __name__ == "__main__":
    unittest.main()
