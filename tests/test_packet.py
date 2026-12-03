"""Regression tests for dnswire.packet: headers, RDATA, OPT and RFC 4034."""
import struct
import unittest

from dnswire import canonicalize_rrset, evaluate_case, parse_packet
from dnswire.name import DnsWireError


# ---------------------------------------------------------------------------
# Minimal wire builders
# ---------------------------------------------------------------------------

def header(pid=0, flags=0x8180, qd=0, an=0, ns=0, ar=0):
    return struct.pack("!HHHHHH", pid, flags, qd, an, ns, ar)


def question(name=b"\x07example\x03com\x00", qtype=1, qclass=1):
    return name + struct.pack("!HH", qtype, qclass)


def rr(name, rtype, rclass, ttl, rdata):
    if isinstance(name, str):
        name = name.encode("latin-1")
    return name + struct.pack("!HHIH", rtype, rclass, ttl, len(rdata)) + rdata


def ptr(target):
    return struct.pack("!H", 0xC000 | target)


def opt(udp=4096, ext_rcode=0, version=0, do=0, z_flags=0, options=b"", owner=b"\x00"):
    ttl = (ext_rcode << 24) | (version << 16) | (do << 15) | (z_flags & 0x7FFF)
    return owner + struct.pack("!HHIH", 41, udp, ttl, len(options)) + options


def opt_option(code, data):
    return struct.pack("!HH", code, len(data)) + data


def txt_wire(*strings):
    return b"".join(bytes([len(s)]) + s for s in strings)


def name_wire(*labels):
    return b"".join(bytes([len(l)]) + l for l in labels) + b"\x00"


def run(hex_string):
    return evaluate_case(
        {"name": "t", "operations": [{"op": "parse_packet", "hex": hex_string}]}
    )["results"][0]


class HeaderTest(unittest.TestCase):
    def test_all_flag_bits_are_decoded(self):
        # qr=1 opcode=5 aa=1 tc=1 rd=1 ra=1 z=1 ad=1 cd=1 rcode=0xF
        flags = 0b10101_1_1_1_1_1_1_1_1111
        packet = header(pid=0xABCD, flags=flags)
        result = parse_packet(packet)
        self.assertTrue(result["ok"])
        h = result["header"]
        self.assertEqual(h["id"], 0xABCD)
        self.assertEqual((h["qr"], h["opcode"], h["aa"], h["tc"]), (1, 5, 1, 1))
        self.assertEqual((h["rd"], h["ra"], h["z"], h["ad"], h["cd"]), (1, 1, 1, 1, 1))
        self.assertEqual(h["rcode"], 0xF)
        self.assertEqual(h["extended_rcode"], 0xF)

    def test_truncated_header(self):
        for length in (0, 1, 11):
            result = parse_packet(b"\x00" * length)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "truncated_header")
            self.assertIsNone(result["header"])


class FramingTest(unittest.TestCase):
    def test_trailing_bytes_are_rejected(self):
        packet = header(qd=1) + question() + b"\x00"
        result = parse_packet(packet)
        self.assertEqual(result["error_code"], "trailing_bytes")

    def test_truncated_question_fixed_fields(self):
        packet = header(qd=1) + name_wire(b"example", b"com") + b"\x00\x01"
        self.assertEqual(parse_packet(packet)["error_code"], "truncated_section")

    def test_truncated_rr_fixed_header(self):
        packet = header(an=1) + name_wire(b"example", b"com") + b"\x00\x01\x00\x01"
        self.assertEqual(parse_packet(packet)["error_code"], "truncated_section")

    def test_rdlength_running_past_packet(self):
        body = name_wire(b"example", b"com") + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00"
        packet = header(an=1) + body
        self.assertEqual(parse_packet(packet)["error_code"], "truncated_section")

    def test_root_owner_terminated_by_final_byte(self):
        # The owner root zero is the last octet of an otherwise truncated RR,
        # so the name must decode cleanly before truncated_section is raised.
        packet = header(an=1) + b"\x00"
        self.assertEqual(parse_packet(packet)["error_code"], "truncated_section")

    def test_malformed_name_inside_rdata_returns_stable_code(self):
        # CNAME RDATA begins with a reserved 0x40 label type.
        owner = name_wire(b"example", b"com")
        rdata = b"\x40abc"
        packet = header(an=1) + rr(owner, 5, 1, 60, rdata)
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_label_type")

    def test_parse_never_raises_on_garbage(self):
        for garbage in (b"", b"\x00", b"\xff" * 3, b"\xc0\x00" * 6, b"\x40" * 20):
            result = parse_packet(garbage)
            self.assertIn(result["error_code"], (
                "truncated_header", "truncated_name", "invalid_label_type",
                "pointer_loop", "pointer_out_of_bounds", "forward_pointer",
                "truncated_section", "name_too_long", "pointer_limit",
                "forbidden_compression", "invalid_rdata", "invalid_opt",
                "trailing_bytes",
            ))


class AddressRdataTest(unittest.TestCase):
    def test_a_record(self):
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 1, 1, 300, b"\x5d\xb8\xd8\x22")
        result = parse_packet(packet)
        self.assertTrue(result["ok"])
        self.assertEqual(result["answers"][0]["rdata"]["address"], "93.184.216.34")

    def test_a_wrong_size_is_invalid_rdata(self):
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 1, 1, 300, b"\x0a\x00\x01")
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_rdata")

    def test_aaaa_record(self):
        addr = bytes.fromhex("20010db8000000000000000000000001")
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 28, 1, 300, addr)
        result = parse_packet(packet)
        self.assertTrue(result["ok"])
        self.assertEqual(result["answers"][0]["rdata"]["address"], "2001:db8::1")

    def test_aaaa_wrong_size_is_invalid_rdata(self):
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 28, 1, 300, b"\x00" * 15)
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_rdata")


class NameBearingRdataTest(unittest.TestCase):
    def _base(self):
        # Offset 12: example.com. owner name reused by compression pointers.
        owner = name_wire(b"example", b"com")
        return 12, owner

    def test_cname_with_compressed_target(self):
        off, owner = self._base()
        rdata = name_wire(b"target", b"example", b"com")
        target_off = off + len(owner) + 10  # start of this RR's RDATA
        # Rewrite the target's "example.com." suffix as a pointer to offset 12.
        rdata = b"\x06target" + ptr(off)
        packet = header(an=1) + rr(owner, 5, 1, 300, rdata)
        result = parse_packet(packet)
        self.assertTrue(result["ok"], result["error_code"])
        self.assertEqual(result["answers"][0]["rdata"]["target"], "target.example.com.")

    def test_ns_and_ptr_and_mx(self):
        off, owner = self._base()
        ns_rdata = b"\x02ns" + ptr(off)
        ptr_rdata = b"\x03rev" + ptr(off)
        mx_rdata = struct.pack("!H", 20) + b"\x04mail" + ptr(off)
        packet = (
            header(an=3)
            + rr(owner, 2, 1, 300, ns_rdata)
            + rr(owner, 12, 1, 300, ptr_rdata)
            + rr(owner, 15, 1, 300, mx_rdata)
        )
        result = parse_packet(packet)
        self.assertTrue(result["ok"], result["error_code"])
        answers = result["answers"]
        self.assertEqual(answers[0]["type_name"], "NS")
        self.assertEqual(answers[0]["rdata"]["target"], "ns.example.com.")
        self.assertEqual(answers[1]["rdata"]["target"], "rev.example.com.")
        self.assertEqual(answers[2]["rdata"]["preference"], 20)
        self.assertEqual(answers[2]["rdata"]["exchange"], "mail.example.com.")

    def test_soa_with_compressed_names_and_fixed_fields(self):
        off, owner = self._base()
        rdata = (
            b"\x03ns1" + ptr(off)
            + b"\x05admin" + ptr(off)
            + struct.pack("!IIIII", 1, 7200, 900, 1209600, 300)
        )
        packet = header(ns=1) + rr(owner, 6, 1, 3600, rdata)
        result = parse_packet(packet)
        self.assertTrue(result["ok"], result["error_code"])
        soa = result["authorities"][0]["rdata"]
        self.assertEqual(soa["mname"], "ns1.example.com.")
        self.assertEqual(soa["rname"], "admin.example.com.")
        self.assertEqual((soa["serial"], soa["minimum"]), (1, 300))

    def test_name_rdata_with_trailing_bytes_is_invalid(self):
        off, owner = self._base()
        rdata = b"\x02ns" + ptr(off) + b"\x00"  # extra octet after the name
        packet = header(an=1) + rr(owner, 2, 1, 300, rdata)
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_rdata")


class TxtRdataTest(unittest.TestCase):
    def test_multiple_character_strings(self):
        rdata = txt_wire(b"v=spf1 ", b"-all")
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 16, 1, 300, rdata)
        result = parse_packet(packet)
        self.assertTrue(result["ok"], result["error_code"])
        txt = result["answers"][0]["rdata"]
        self.assertEqual(txt["strings"], ["v=spf1 ", "-all"])
        self.assertEqual(txt["text"], "v=spf1 -all")

    def test_empty_rdata_rejected(self):
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 16, 1, 300, b"")
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_rdata")

    def test_character_string_overrun_rejected(self):
        rdata = b"\x05ab"  # claims 5 octets but only 2 remain
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 16, 1, 300, rdata)
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_rdata")


class SrvRdataTest(unittest.TestCase):
    def test_uncompressed_target_parses(self):
        rdata = struct.pack("!HHH", 10, 20, 5060) + name_wire(b"sip", b"example", b"com")
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 33, 1, 60, rdata)
        result = parse_packet(packet)
        self.assertTrue(result["ok"], result["error_code"])
        srv = result["answers"][0]["rdata"]
        self.assertEqual((srv["priority"], srv["weight"], srv["port"]), (10, 20, 5060))
        self.assertEqual(srv["target"], "sip.example.com.")

    def test_compressed_target_is_forbidden(self):
        # Owner example.com. lives at 12; SRV target reuses it via pointer.
        owner = name_wire(b"example", b"com")
        rdata = struct.pack("!HHH", 10, 5, 443) + ptr(12)
        packet = header(an=1) + rr(owner, 33, 1, 60, rdata)
        self.assertEqual(parse_packet(packet)["error_code"], "forbidden_compression")


class OptRdataTest(unittest.TestCase):
    def test_opt_extended_rcode_and_options(self):
        options = opt_option(10, b"\xca\xfe") + opt_option(8, b"")
        # flags 0x8581: qr=1 aa=1 ra=1 ad=1 cd=1, base rcode=1
        packet = header(ar=1, flags=0x8581) + opt(ext_rcode=1, do=1, options=options)
        result = parse_packet(packet)
        self.assertTrue(result["ok"], result["error_code"])
        h = result["header"]
        self.assertEqual(h["rcode"], 1)
        self.assertEqual(h["extended_rcode"], 0x11)
        meta = result["additionals"][0]
        self.assertEqual(meta["type_name"], "OPT")
        self.assertEqual(meta["rdata"]["udp_payload_size"], 4096)
        self.assertEqual(meta["rdata"]["ext_rcode"], 1)
        self.assertEqual(meta["rdata"]["edns_version"], 0)
        self.assertEqual(meta["rdata"]["do"], 1)
        self.assertEqual(meta["rdata"]["z_flags"], 0)
        codes = [(o["code"], o["length"], o["data_hex"]) for o in meta["rdata"]["options"]]
        self.assertEqual(codes, [(10, 2, "cafe"), (8, 0, "")])

    def test_opt_option_length_overrun(self):
        packet = header(ar=1) + opt(options=b"\x00\x0a\x00\x09\xca\xfe")
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_opt")

    def test_opt_truncated_option_header(self):
        packet = header(ar=1) + opt(options=b"\x00\x0a\x00")
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_opt")

    def test_two_opt_records_rejected(self):
        packet = header(ar=2) + opt() + opt()
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_opt")

    def test_opt_outside_additionals_rejected(self):
        packet = header(an=1) + opt()
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_opt")

    def test_opt_with_non_root_owner_rejected(self):
        packet = header(ar=1) + opt(owner=name_wire(b"example", b"com"))
        self.assertEqual(parse_packet(packet)["error_code"], "invalid_opt")

    def test_packet_without_opt_keeps_base_rcode(self):
        packet = header(flags=0x8183)  # rcode = 3 (NXDOMAIN)
        result = parse_packet(packet)
        self.assertTrue(result["ok"])
        self.assertEqual(result["header"]["rcode"], 3)
        self.assertEqual(result["header"]["extended_rcode"], 3)


class SchemaTest(unittest.TestCase):
    def test_invalid_hex_string(self):
        report = evaluate_case(
            {"operations": [{"op": "parse_packet", "hex": "zz"}]}
        )
        self.assertFalse(report["valid"])

    def test_odd_length_hex(self):
        report = evaluate_case(
            {"operations": [{"op": "parse_packet", "hex": "abc"}]}
        )
        self.assertFalse(report["valid"])

    def test_unknown_op(self):
        report = evaluate_case({"operations": [{"op": "nope", "hex": ""}]})
        self.assertFalse(report["valid"])

    def test_bad_section(self):
        report = evaluate_case(
            {"operations": [{"op": "canonicalize_rrset", "hex": "", "section": "nope"}]}
        )
        self.assertFalse(report["valid"])

    def test_missing_operations(self):
        report = evaluate_case({})
        self.assertFalse(report["valid"])


class CanonicalRrsetTest(unittest.TestCase):
    def test_owner_and_rdata_names_are_lowercased_and_decompressed(self):
        owner = name_wire(b"Example", b"COM")
        # Two compressed NS targets plus one duplicate after canonicalization.
        r1 = b"\x03NS1" + ptr(12)
        r2 = b"\x03ns2" + b"\x07example\x03com\x00"
        r3 = b"\x03ns1" + ptr(12)  # wire-different but canonical-equal to r1
        packet = (
            header(an=3)
            + rr(owner, 2, 1, 300, r1)
            + rr(owner, 2, 1, 120, r2)
            + rr(owner, 2, 1, 240, r3)
        )
        result = canonicalize_rrset(packet)
        self.assertTrue(result["ok"], result["error_code"])
        rrset = result["rrsets"][0]
        self.assertEqual(rrset["owner"], "example.com.")
        self.assertEqual(rrset["min_ttl"], 120)
        self.assertEqual(rrset["raw_count"], 3)
        self.assertEqual(rrset["deduped_count"], 2)
        self.assertEqual(
            [r["canonical_rdata_hex"] for r in rrset["records"]],
            [
                (b"\x03ns1" + b"\x07example\x03com\x00").hex(),
                (b"\x03ns2" + b"\x07example\x03com\x00").hex(),
            ],
        )

    def test_rrset_sorted_by_canonical_name_order_then_type(self):
        # z.example.com NS, example.com A, a.example.com A -> canonical
        # RRset order: example.com A, a.example.com A, z.example.com NS.
        ex = name_wire(b"example", b"com")
        a_ex = name_wire(b"a", b"example", b"com")
        z_ex = name_wire(b"z", b"example", b"com")
        packet = (
            header(an=3)
            + rr(z_ex, 2, 1, 60, b"\x02ns" + b"\x07example\x03com\x00")
            + rr(ex, 1, 1, 60, b"\x0a\x00\x00\x02")
            + rr(a_ex, 1, 1, 60, b"\x0a\x00\x00\x01")
        )
        result = canonicalize_rrset(packet)
        self.assertTrue(result["ok"], result["error_code"])
        keys = [(r["owner"], r["type"]) for r in result["rrsets"]]
        self.assertEqual(
            keys,
            [("example.com.", 1), ("a.example.com.", 1), ("z.example.com.", 2)],
        )

    def test_txt_rdata_case_is_preserved(self):
        rdata = txt_wire(b"HeLLo")
        packet = header(an=1) + rr(name_wire(b"example", b"com"), 16, 1, 60, rdata)
        result = canonicalize_rrset(packet)
        self.assertTrue(result["ok"])
        self.assertEqual(
            result["rrsets"][0]["records"][0]["canonical_rdata_hex"],
            rdata.hex(),
        )

    def test_mx_and_soa_canonical_rdata(self):
        owner = name_wire(b"example", b"com")
        mx = struct.pack("!H", 10) + b"\x04MAIL" + ptr(12)
        soa = (
            b"\x03NS1" + ptr(12)
            + b"\x05Admin" + ptr(12)
            + struct.pack("!IIIII", 9, 7200, 900, 1209600, 300)
        )
        packet = header(an=2) + rr(owner, 15, 1, 60, mx) + rr(owner, 6, 1, 60, soa)
        result = canonicalize_rrset(packet)
        self.assertTrue(result["ok"], result["error_code"])
        by_type = {r["type"]: r for r in result["rrsets"]}
        self.assertEqual(
            by_type[15]["records"][0]["canonical_rdata_hex"],
            (struct.pack("!H", 10) + b"\x04mail" + b"\x07example\x03com\x00").hex(),
        )
        canonical_soa = (
            b"\x03ns1" + b"\x07example\x03com\x00"
            + b"\x05admin" + b"\x07example\x03com\x00"
            + struct.pack("!IIIII", 9, 7200, 900, 1209600, 300)
        )
        self.assertEqual(
            by_type[6]["records"][0]["canonical_rdata_hex"], canonical_soa.hex()
        )

    def test_opt_records_are_excluded_from_rrsets(self):
        packet = header(an=1, ar=1) + rr(
            name_wire(b"example", b"com"), 1, 1, 60, b"\x0a\x00\x00\x01"
        ) + opt()
        result = canonicalize_rrset(packet, section="additionals")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rrsets"], [])

    def test_canonicalize_propagates_wire_error_code(self):
        result = canonicalize_rrset(b"\x00" * 5)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "truncated_header")

    def test_canonicalize_authorities_section(self):
        owner = name_wire(b"example", b"com")
        rdata = b"\x03NS1" + b"\x07example\x03com\x00"
        packet = header(ns=1) + rr(owner, 2, 1, 3600, rdata)
        result = canonicalize_rrset(packet, section="authorities")
        self.assertTrue(result["ok"], result["error_code"])
        self.assertEqual(result["section"], "authorities")
        self.assertEqual(result["rrsets"][0]["owner"], "example.com.")

    def test_canonicalize_with_forward_pointer_enabled(self):
        # Two questions: the first owner uses a forward compression pointer to
        # the full name carried by the second question. No RR shares the
        # target's wire bytes, so section framing stays unambiguous.
        full_name = name_wire(b"forward", b"example", b"com")
        head = header(qd=2)
        first_q_start = len(head)
        # First question = pointer + qtype/qclass (6 octets); target follows.
        target_abs = first_q_start + 6
        second_q_abs = target_abs + len(full_name)
        first_question = ptr(target_abs) + struct.pack("!HH", 1, 1)
        second_question = full_name + struct.pack("!HH", 28, 1)
        packet = head + first_question + second_question
        # Sanity: nothing overlaps and the second question starts where claimed.
        self.assertEqual(first_q_start + 6 + len(full_name), second_q_abs)
        denied = parse_packet(packet)
        self.assertEqual(denied["error_code"], "forward_pointer")
        allowed = parse_packet(packet, allow_forward_pointers=True)
        self.assertTrue(allowed["ok"], allowed["error_code"])
        self.assertEqual(allowed["questions"][0]["qname"], "forward.example.com.")
        self.assertEqual(allowed["questions"][1]["qname"], "forward.example.com.")
        self.assertEqual(allowed["questions"][0]["qtype"], 1)
        self.assertEqual(allowed["questions"][1]["qtype"], 28)


class StrictFixtureTest(unittest.TestCase):
    """Lock in the exact error-code/value contract of the strict fixture."""

    def test_strict_fixture_end_to_end(self):
        import json
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "fixtures" / "strict_dnswire.json"
        report = evaluate_case(json.loads(path.read_text(encoding="utf-8")))
        self.assertTrue(report["valid"], report["error"])
        codes = [
            r.get("error_code")
            for r in report["results"]
            if "error_code" in r and "rrsets" not in r
        ]
        self.assertEqual(
            codes,
            [
                "trailing_bytes",
                "invalid_label_type",
                "pointer_loop",
                "pointer_loop",
                "forward_pointer",
                "name_too_long",
                None,
                "forbidden_compression",
            ],
        )


if __name__ == "__main__":
    unittest.main()