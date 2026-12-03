"""Unit tests for the strict RFC 4632/4291/5952 cidrmesh engine."""
import json
import unittest
from pathlib import Path

from cidrmesh import (
    evaluate_case,
    exclude_cidrs,
    format_address,
    lookup_routes,
    parse_address,
    parse_cidr,
    summarize_cidrs,
)

ROOT = Path(__file__).resolve().parent.parent


class BasicCidrMeshTest(unittest.TestCase):
    def test_basic_parse_and_lookup(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["network"], "10.0.0.0/24")
        self.assertEqual(r[0]["address_count"], 256)
        self.assertEqual(r[1]["matches"][0]["route_id"], "r2")
        self.assertEqual(r[1]["matches"][1]["route_id"], "r1")

    def test_basic_summarize_and_exclude(self):
        case = json.loads((ROOT / "fixtures/basic_routes.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[2]["cidrs"], ["10.0.0.0/24", "10.0.2.0/24"])
        self.assertEqual(r[3]["cidrs"], ["10.0.2.0/24"])


class StrictAddressLexerTest(unittest.TestCase):
    def test_ipv4_canonical_parse_and_format(self):
        self.assertEqual(parse_address("0.0.0.0"), (4, 0))
        self.assertEqual(parse_address("255.255.255.255"), (4, (1 << 32) - 1))
        self.assertEqual(parse_address("192.0.2.1"), (4, int.from_bytes(
            bytes((192, 0, 2, 1)), "big")))
        self.assertEqual(format_address(4, 0xC0000201), "192.0.2.1")

    def test_ipv4_leading_zeros_and_shorthand_rejected(self):
        for text in ("010.0.0.1", "10.00.0.1", "00.0.0.0", "10.0.0.01",
                     "10.1", "10.0.0", "10.0.0.1.2", "256.0.0.1",
                     "10.0.0.-1", "+10.0.0.1", "10.0.0.a"):
            with self.assertRaises(ValueError, msg=text):
                parse_address(text)

    def test_whitespace_and_zone_indices_rejected(self):
        for text in (" 10.0.0.1", "10.0.0.1 ", "fe80::1%eth0",
                     "fe80::1%1", " 2001:db8::1", "2001:db8::1 ", " "):
            with self.assertRaises(ValueError, msg=text):
                parse_address(text)

    def test_ipv6_canonical_full_and_compressed(self):
        self.assertEqual(parse_address("2001:db8::1")[0], 6)
        self.assertEqual(parse_address("::"), (6, 0))
        self.assertEqual(parse_address("::1"), (6, 1))
        self.assertEqual(
            parse_address("2001:0db8:0000:0000:0000:0000:0000:0001"),
            parse_address("2001:db8::1"),
        )
        # Embedded strict IPv4 occupies the final 32 bits only.
        self.assertEqual(parse_address("::ffff:192.0.2.1"),
                         (6, 0xFFFF00000000 + 0xC0000201))

    def test_double_colon_and_bad_compression_rejected(self):
        for text in ("2001::db8::1", ":::", "1::2::3",
                     "1:2:3:4:5:6:7::8", "1::2:3:4:5:6:7:8",
                     "1:2:3:4:5:6:7:8:9", "1:2:3:4:5:6:7",
                     "12345::1", "gggg::1", "1:2:3:4:5:6:7:8:"):
            with self.assertRaises(ValueError, msg=text):
                parse_address(text)

    def test_embedded_ipv4_must_be_strict_and_terminal(self):
        for text in ("::ffff:010.0.0.1", "64:ff9b::192.0.2.256",
                     "1:2:3:4:5:6:7:1.2.3.4", "1::1.2.3.4:5",
                     "1.2.3.4::"):
            with self.assertRaises(ValueError, msg=text):
                parse_address(text)
        # Deprecated IPv4-compatible form is lexically valid IPv6.
        self.assertEqual(parse_address("::192.0.2.1"),
                         (6, 0xC0000201))

    def test_rfc5952_canonical_formatting(self):
        cases = {
            "2001:0db8:0000:0000:0000:0000:0000:0001": "2001:db8::1",
            "2001:db8:0:0:1:0:0:1": "2001:db8::1:0:0:1",
            "2001:0:0:1:0:0:0:1": "2001:0:0:1::1",
            "2001:0:0:0:1:0:0:1": "2001::1:0:0:1",
            "1:0:0:1:0:0:0:1": "1:0:0:1::1",
            "100:0:0:0:0:0:0:0": "100::",
            "0:0:0:0:0:0:0:0": "::",
            "0:0:0:0:0:0:0:1": "::1",
            "2001:db8::192.0.2.1": "2001:db8::c000:201",
            "::ffff:192.0.2.1": "::ffff:c000:201",
        }
        for raw, expected in cases.items():
            version, value = parse_address(raw)
            self.assertEqual(format_address(version, value), expected)


class StrictCidrParseTest(unittest.TestCase):
    def test_nonzero_host_bits_strict_and_lenient(self):
        rejected = parse_cidr("10.0.0.1/24")
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error_code"], "NON_ZERO_HOST_BITS")
        masked = parse_cidr("10.0.0.1/24", strict_host_bits=False)
        self.assertTrue(masked["ok"])
        self.assertEqual(masked["network"], "10.0.0.0/24")
        self.assertEqual(masked["last_address"], "10.0.0.255")
        self.assertEqual(masked["address_count"], 256)

    def test_invalid_address_surfaces_invalid_address(self):
        for text in ("010.0.0.0/8", "2001::db8::/32", "10.0.0/24",
                     "fe80::1%eth0/64", "/24"):
            out = parse_cidr(text)
            self.assertEqual(out["error_code"], "INVALID_ADDRESS", text)

    def test_invalid_prefix_length_classification(self):
        for text in ("10.0.0.0", "10.0.0.0/", "10.0.0.0/-1", "10.0.0.0/08",
                     "10.0.0.0/33", "10.0.0.0/1x", "10.0.0.0/1/2",
                     "2001:db8::/129", "2001:db8::/00"):
            out = parse_cidr(text)
            self.assertEqual(out["error_code"], "INVALID_PREFIX", text)

    def test_boundary_prefix_lengths(self):
        v4_zero = parse_cidr("0.0.0.0/0")
        self.assertTrue(v4_zero["ok"])
        self.assertEqual(v4_zero["address_count"], 1 << 32)
        self.assertEqual(v4_zero["last_address"], "255.255.255.255")
        v4_host = parse_cidr("192.0.2.1/32")
        self.assertEqual(v4_host["first_address"], "192.0.2.1")
        self.assertEqual(v4_host["last_address"], "192.0.2.1")
        v6_zero = parse_cidr("::/0")
        self.assertEqual(v6_zero["address_count"], 1 << 128)
        v6_host = parse_cidr("2001:db8::1/128")
        self.assertEqual(v6_host["network"], "2001:db8::1/128")

    def test_ipv4_mapped_detection(self):
        out = parse_cidr("::ffff:192.0.2.0/120")
        self.assertTrue(out["ok"])
        self.assertTrue(out["is_ipv4_mapped"])
        self.assertEqual(out["mapped_ipv4"], "192.0.2.0/24")
        self.assertEqual(out["network"], "::ffff:c000:200/120")
        base = parse_cidr("::ffff:0:0/96")
        self.assertTrue(base["is_ipv4_mapped"])
        self.assertEqual(base["mapped_ipv4"], "0.0.0.0/0")
        for text in ("::fffe:0:0/96", "::ffff:0:0/95", "::/0",
                     "2001:db8::/64", "192.0.2.0/24"):
            self.assertFalse(parse_cidr(text)["is_ipv4_mapped"], text)
            self.assertIsNone(parse_cidr(text)["mapped_ipv4"], text)


class LookupRoutingTest(unittest.TestCase):
    ROUTES = [
        {"id": "r_metric_high", "cidr": "10.10.0.0/24", "action": "allow", "metric": 50},
        {"id": "r_metric_low", "cidr": "10.10.0.0/24", "action": "deny", "metric": 5},
        {"id": "r_tie_first", "cidr": "10.20.0.0/24", "action": "allow", "metric": 10},
        {"id": "r_tie_second", "cidr": "10.20.0.0/24", "action": "deny", "metric": 10},
        {"id": "r_long", "cidr": "10.0.1.0/24", "action": "allow", "metric": 99},
        {"id": "r_short", "cidr": "10.0.0.0/16", "action": "deny", "metric": 0},
    ]

    def test_metric_then_insertion_tie_break(self):
        out = lookup_routes(self.ROUTES, ["10.10.0.5", "10.20.0.5"])
        self.assertTrue(out["ok"])
        self.assertEqual([m["route_id"] for m in out["matches"]],
                         ["r_metric_low", "r_tie_first"])

    def test_longest_prefix_beats_metric(self):
        out = lookup_routes(self.ROUTES, ["10.0.1.9", "10.0.2.9", "11.0.0.1"])
        self.assertEqual(out["matches"][0]["route_id"], "r_long")
        self.assertEqual(out["matches"][0]["prefix_len"], 24)
        self.assertEqual(out["matches"][1]["route_id"], "r_short")
        no_match = out["matches"][2]
        self.assertFalse(no_match["matched"])
        self.assertEqual(no_match["action"], "no_match")

    def test_invalid_query_does_not_abort(self):
        out = lookup_routes(self.ROUTES, ["bad-address", "10.10.0.5"])
        self.assertTrue(out["ok"])
        self.assertFalse(out["matches"][0]["ok"])
        self.assertEqual(out["matches"][0]["error_code"], "INVALID_ADDRESS")
        self.assertTrue(out["matches"][1]["ok"])
        self.assertEqual(out["matches"][1]["route_id"], "r_metric_low")

    def test_bad_route_cidr_fails_operation_with_empty_matches(self):
        routes = [{"id": "x", "cidr": "10.0.0.0/33", "action": "allow"}]
        out = lookup_routes(routes, ["10.0.0.1"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "INVALID_PREFIX")
        self.assertEqual(out["matches"], [])

    def test_separate_policy_keeps_mapped_address_on_v6_table(self):
        routes = [
            {"id": "v4_deny", "cidr": "192.0.2.0/24", "action": "deny", "metric": 1},
            {"id": "v6_default", "cidr": "::/0", "action": "allow", "metric": 100},
        ]
        out = lookup_routes(routes, ["::ffff:192.0.2.1"],
                            ipv4_mapped_policy="separate")
        match = out["matches"][0]
        self.assertEqual(match["effective_version"], 6)
        self.assertEqual(match["effective_address"], "::ffff:c000:201")
        self.assertEqual(match["route_id"], "v6_default")

    def test_map_to_ipv4_policy_uses_v4_table_exclusively(self):
        routes = [
            {"id": "v4_deny", "cidr": "192.0.2.0/24", "action": "deny", "metric": 1},
            {"id": "v6_default", "cidr": "::/0", "action": "allow", "metric": 100},
        ]
        out = lookup_routes(routes, ["::ffff:192.0.2.1"],
                            ipv4_mapped_policy="map_to_ipv4")
        match = out["matches"][0]
        self.assertEqual(match["effective_version"], 4)
        self.assertEqual(match["effective_address"], "192.0.2.1")
        self.assertEqual(match["route_id"], "v4_deny")
        self.assertEqual(match["cidr"], "192.0.2.0/24")

    def test_mapped_query_without_v4_route_is_no_match(self):
        routes = [{"id": "v6_default", "cidr": "::/0", "action": "allow"}]
        out = lookup_routes(routes, ["::ffff:1.2.3.4"],
                            ipv4_mapped_policy="map_to_ipv4")
        match = out["matches"][0]
        self.assertEqual(match["effective_version"], 4)
        self.assertFalse(match["matched"])
        self.assertEqual(match["action"], "no_match")

    def test_non_mapped_v6_never_translates(self):
        routes = [
            {"id": "v4_deny", "cidr": "192.0.2.0/24", "action": "deny"},
            {"id": "v6_default", "cidr": "::/0", "action": "allow"},
        ]
        out = lookup_routes(
            routes, ["::192.0.2.1", "64:ff9b::192.0.2.1"],
            ipv4_mapped_policy="map_to_ipv4",
        )
        for match in out["matches"]:
            self.assertEqual(match["effective_version"], 6)
            self.assertEqual(match["route_id"], "v6_default")


class SummarizeTest(unittest.TestCase):
    def test_recursive_even_odd_sibling_merges(self):
        out = summarize_cidrs([
            "10.1.0.128/25", "10.1.0.64/26", "10.1.0.0/26",
            "10.0.1.0/24", "10.0.2.0/24",
        ])
        self.assertTrue(out["ok"])
        self.assertEqual(out["input_count"], 5)
        self.assertEqual(out["cidrs"],
                         ["10.0.1.0/24", "10.0.2.0/24", "10.1.0.0/24"])

    def test_unaligned_neighbors_never_merge(self):
        out = summarize_cidrs(["10.0.1.0/24", "10.0.2.0/24"])
        self.assertEqual(out["cidrs"], ["10.0.1.0/24", "10.0.2.0/24"])
        out = summarize_cidrs(["10.0.3.0/24", "10.0.4.0/24"])
        self.assertEqual(out["cidrs"], ["10.0.3.0/24", "10.0.4.0/24"])

    def test_aligned_siblings_merge_and_recurse(self):
        self.assertEqual(summarize_cidrs(
            ["10.0.0.0/24", "10.0.1.0/24"])["cidrs"], ["10.0.0.0/23"])
        self.assertEqual(summarize_cidrs(
            ["10.0.2.0/24", "10.0.3.0/24"])["cidrs"], ["10.0.2.0/23"])
        self.assertEqual(summarize_cidrs(
            ["10.0.0.0/24", "10.0.1.0/24", "10.0.2.0/24",
             "10.0.3.0/24"])["cidrs"], ["10.0.0.0/22"])

    def test_duplicates_overlaps_and_containment(self):
        out = summarize_cidrs([
            "10.0.0.0/24", "10.0.0.0/24",
            "10.0.0.128/25", "10.0.0.0/16",
        ])
        self.assertEqual(out["cidrs"], ["10.0.0.0/16"])

    def test_ipv6_recursive_merge_and_family_order(self):
        out = summarize_cidrs([
            "2001:db8::/34", "2001:db8:4000::/34",
            "2001:db8:8000::/34", "2001:db8:c000::/34",
        ])
        self.assertEqual(out["ipv6_cidrs"], ["2001:db8::/32"])
        mixed = summarize_cidrs(["10.0.0.0/24", "2001:db8::/32"])
        self.assertEqual(mixed["ipv4_cidrs"], ["10.0.0.0/24"])
        self.assertEqual(mixed["ipv6_cidrs"], ["2001:db8::/32"])
        self.assertEqual(mixed["cidrs"], ["10.0.0.0/24", "2001:db8::/32"])

    def test_invalid_and_host_bit_failures(self):
        out = summarize_cidrs(["10.0.0.0/8", "010.0.0.0/8"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "INVALID_ADDRESS")
        out = summarize_cidrs(["10.0.0.1/24"])
        self.assertEqual(out["error_code"], "NON_ZERO_HOST_BITS")


class ExcludeTest(unittest.TestCase):
    def test_fixture_style_split(self):
        out = exclude_cidrs(["10.0.0.0/24"], ["10.0.0.64/26"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["cidrs"], ["10.0.0.0/26", "10.0.0.128/25"])

    def test_single_address_exclusion_minimal_cover(self):
        out = exclude_cidrs(["10.0.0.0/24"], ["10.0.0.1/32"])
        self.assertEqual(out["cidrs"], [
            "10.0.0.0/32", "10.0.0.2/31", "10.0.0.4/30", "10.0.0.8/29",
            "10.0.0.16/28", "10.0.0.32/27", "10.0.0.64/26",
            "10.0.0.128/25",
        ])

    def test_multiple_exclusions_and_full_cover(self):
        out = exclude_cidrs(["10.0.0.0/24"],
                            ["10.0.0.0/26", "10.0.0.128/25"])
        self.assertEqual(out["cidrs"], ["10.0.0.64/26"])
        self.assertEqual(
            exclude_cidrs(["10.0.0.0/24"], ["10.0.0.0/24"])["cidrs"], [])
        self.assertEqual(exclude_cidrs([], [])["cidrs"], [])

    def test_default_route_splits(self):
        self.assertEqual(exclude_cidrs(["::/0"], ["::/1"])["cidrs"],
                         ["8000::/1"])
        self.assertEqual(exclude_cidrs(["::/0"], ["8000::/1"])["cidrs"],
                         ["::/1"])
        out = exclude_cidrs(["0.0.0.0/0"], ["10.0.0.0/8"])
        self.assertEqual(out["cidrs"], [
            "0.0.0.0/5", "8.0.0.0/7", "11.0.0.0/8", "12.0.0.0/6",
            "16.0.0.0/4", "32.0.0.0/3", "64.0.0.0/2", "128.0.0.0/1",
        ])

    def test_families_are_isolated(self):
        out = exclude_cidrs(["10.0.0.0/24", "2001:db8::/32"],
                            ["10.0.0.0/24", "2001:db8::/33"])
        self.assertEqual(out["cidrs"], ["2001:db8:8000::/33"])
        out = exclude_cidrs(["10.0.0.0/24"], ["2001:db8::/32"])
        self.assertEqual(out["cidrs"], ["10.0.0.0/24"])

    def test_invalid_inputs_fail_operation(self):
        out = exclude_cidrs(["10.0.0.0/24"], ["10.0.0.0/08"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_code"], "INVALID_PREFIX")
        out = exclude_cidrs(["10.0.0.1/24"], [])
        self.assertEqual(out["error_code"], "NON_ZERO_HOST_BITS")


class SchemaValidationTest(unittest.TestCase):
    def _invalid(self, case):
        report = evaluate_case(case)
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertIsInstance(report["error"], str)

    def test_invalid_schemas_rejected(self):
        self._invalid({"operations": "x"})
        self._invalid({"operations": [{"op": "frobnicate"}]})
        self._invalid({"operations": [
            {"op": "summarize", "strict_host_bits": "yes", "cidrs": []}]})
        self._invalid({"operations": [{"op": "lookup", "queries": []}]})
        self._invalid({"operations": [{"op": "lookup", "routes": [
            {"id": "", "cidr": "1.1.1.0/24", "action": "allow"}],
            "queries": []}]})
        self._invalid({"operations": [{"op": "lookup", "routes": [
            {"id": "a", "cidr": "1.1.1.0/24", "action": "allow"},
            {"id": "a", "cidr": "2.2.2.0/24", "action": "allow"}],
            "queries": []}]})
        self._invalid({"operations": [{"op": "lookup", "routes": [
            {"id": "a", "cidr": "1.1.1.0/24", "action": "block"}],
            "queries": []}]})
        self._invalid({"operations": [{"op": "lookup", "routes": [
            {"id": "a", "cidr": "1.1.1.0/24", "action": "allow",
             "metric": True}], "queries": []}]})
        self._invalid({"operations": [{"op": "lookup", "routes": [
            {"id": "a", "cidr": "1.1.1.0/24", "action": "allow",
             "next_hop": 7}], "queries": []}]})
        self._invalid({"operations": [{"op": "lookup",
                                       "ipv4_mapped_policy": "nat64",
                                       "routes": [], "queries": []}]})
        self._invalid({"operations": [
            {"op": "summarize", "cidrs": ["1.1.1.0/24", 5]}]})
        self._invalid({"operations": [
            {"op": "exclude", "include": {}, "exclude": []}]})

    def test_empty_operations_and_defaults_are_valid(self):
        report = evaluate_case({"operations": []}, default_name="stem")
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"], [])
        report = evaluate_case({"name": 99, "operations": []},
                               default_name="stem")
        self.assertEqual(report["name"], "stem")


class StrictFixtureContractTest(unittest.TestCase):
    """End-to-end assertions for every operation in the strict fixture."""

    @classmethod
    def setUpClass(cls):
        case = json.loads(
            (ROOT / "fixtures/strict_rfc4632_4291.json").read_text(
                encoding="utf-8"))
        cls.report = evaluate_case(case)

    def test_fixture_case_is_valid(self):
        self.assertTrue(self.report["valid"])
        self.assertEqual(self.report["name"], "strict_rfc4632_4291")

    def test_fixture_parse_results(self):
        results = self.report["results"]
        self.assertEqual(results[0]["error_code"], "NON_ZERO_HOST_BITS")
        self.assertFalse(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["network"], "10.0.0.0/24")
        self.assertEqual(results[2]["error_code"], "INVALID_ADDRESS")
        self.assertEqual(results[3]["error_code"], "INVALID_ADDRESS")
        mapped = results[4]
        self.assertTrue(mapped["ok"])
        self.assertTrue(mapped["is_ipv4_mapped"])
        self.assertEqual(mapped["mapped_ipv4"], "192.0.2.0/24")
        self.assertEqual(mapped["network"], "::ffff:c000:200/120")

    def test_fixture_lookup_tie_breaks(self):
        matches = self.report["results"][5]["matches"]
        self.assertEqual([m["route_id"] for m in matches],
                         ["r_metric_low", "r_tie_first"])

    def test_fixture_mapped_policies(self):
        separate = self.report["results"][6]["matches"][0]
        self.assertEqual(separate["effective_version"], 6)
        self.assertEqual(separate["route_id"], "v6_default")
        mapped = self.report["results"][7]["matches"][0]
        self.assertEqual(mapped["effective_version"], 4)
        self.assertEqual(mapped["effective_address"], "192.0.2.1")
        self.assertEqual(mapped["route_id"], "v4_deny")

    def test_fixture_summarize_and_exclude(self):
        self.assertEqual(self.report["results"][8]["cidrs"],
                         ["10.0.1.0/24", "10.0.2.0/24", "10.1.0.0/24"])
        self.assertEqual(self.report["results"][9]["cidrs"],
                         ["10.0.0.0/26", "10.0.0.128/25"])


if __name__ == "__main__":
    unittest.main()

