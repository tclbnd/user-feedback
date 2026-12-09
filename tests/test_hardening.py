import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def dns_header(flags=0x8180, qd=0, an=0, ns=0, ar=0, ident=0x1234):
    return struct.pack(">HHHHHH", ident, flags, qd, an, ns, ar)


def name(labels, pointer=None):
    if pointer is not None:
        return bytes([0xC0 | (pointer >> 8), pointer & 0xFF])
    out = bytearray()
    for label in labels:
        if isinstance(label, bytes):
            raw = label
        else:
            raw = label.encode()
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    return bytes(out)


def rr(owner, rtype, rclass=1, ttl=60, rdata=b"", section=None):
    return owner + struct.pack(">HHIH", rtype, rclass, ttl, len(rdata)) + rdata


def package(messages, count=None, flags=0, magic=b"DNSW01\x00\x00",
            reserved=0, lengths=None, crcs=None, trailing=b"",
            header_count=None):
    if count is None:
        count = len(messages)
    out = bytearray(struct.pack("<8sII", magic, header_count if header_count is not None else count, flags))
    for i, msg in enumerate(messages):
        mlen = lengths[i] if lengths is not None else len(msg)
        crc = crcs[i] if crcs is not None else (zlib.crc32(msg) & 0xFFFFFFFF)
        out += struct.pack("<HHII", reserved, mlen, 100 + i, crc)
        out += msg
    out += trailing
    return bytes(out)


class DecoderContractTests(unittest.TestCase):
    def run_binary(self, binary, data, timeout=5):
        with tempfile.TemporaryDirectory(dir=str(ROOT / ".tmp")) as td:
            path = Path(td) / "case.dnsw"
            path.write_bytes(data)
            r = subprocess.run([str(ROOT / binary), "decode", str(path)],
                               capture_output=True, text=True, timeout=timeout)
        self.assertNotIn("AddressSanitizer", r.stderr)
        self.assertNotIn("runtime error:", r.stderr)
        if r.returncode == 0:
            return 0, json.loads(r.stdout), r.stderr
        try:
            payload = json.loads(r.stdout)
        except Exception:
            self.fail(f"bad output rc={r.returncode} stdout={r.stdout!r} stderr={r.stderr!r}")
        return 1, payload, r.stderr

    def assert_code(self, data, code, binary="dnswire", timeout=5):
        rc, payload, stderr = self.run_binary(binary, data, timeout)
        self.assertEqual(rc, 1, (payload, stderr))
        self.assertEqual(payload.get("error"), code, (payload, stderr))
        if binary == "dnswire" and (ROOT / "dnswire_asan").exists():
            rc_asan, payload_asan, stderr_asan = self.run_binary(
                "dnswire_asan", data, timeout=10)
            self.assertEqual(rc_asan, 1, (payload_asan, stderr_asan))
            self.assertEqual(payload_asan.get("error"), code,
                             (payload_asan, stderr_asan))
        return payload

    def assert_ok(self, data, binary="dnswire"):
        rc, payload, stderr = self.run_binary(binary, data)
        self.assertEqual(rc, 0, (payload, stderr))
        self.assertTrue(payload["ok"], payload)
        if binary == "dnswire" and (ROOT / "dnswire_asan").exists():
            rc_asan, payload_asan, stderr_asan = self.run_binary(
                "dnswire_asan", data)
            self.assertEqual(rc_asan, 0, (payload_asan, stderr_asan))
            self.assertEqual(payload_asan, payload)
        return payload

    def test_container_codes(self):
        self.assert_code(b"short", "TRUNCATED")
        self.assert_code(b"NOPE0000" + b"\0" * 20, "BAD_MAGIC")
        self.assert_code(package([b""], count=0), "BAD_HEADER")
        self.assert_code(package([dns_header(qd=1)], flags=1), "BAD_HEADER")
        self.assert_code(package([dns_header(qd=1)], reserved=1), "BAD_HEADER")
        bad_len = package([b"x" * 20], lengths=[11])
        self.assert_code(bad_len, "BAD_DNS_HEADER")
        good = dns_header(qd=1) + name(["a"]) + struct.pack(">HH", 1, 1)
        self.assert_code(package([good], crcs=[123]), "BAD_CRC")
        self.assert_code(package([good], trailing=b"x"), "TRAILING_DATA")
        self.assert_code(package([good], lengths=[len(good) + 1], crcs=[zlib.crc32(good) & 0xffffffff]), "TRUNCATED")

    def test_dns_header_codes(self):
        base_q = name(["www", "example", "com"]) + struct.pack(">HH", 1, 1)
        for flags in (0x8180 | 0x0040, 0x8000 | (3 << 11), 0x8000 | (6 << 11),
                      0x8000 | (7 << 11), 0x8000 | (3 << 11) | 0x0040):
            msg = dns_header(flags=flags, qd=1) + base_q
            self.assert_code(package([msg]), "BAD_DNS_HEADER")

    def test_name_pointer_malformed_and_cycles(self):
        # Self pointer at offset 12.
        self.assert_code(package([dns_header(qd=1) + b"\xc0\x0c" + struct.pack(">HH", 1, 1)]),
                         "BAD_POINTER")
        # Pointer into DNS header.
        msg = dns_header(qd=1) + b"\xc0\x0b" + struct.pack(">HH", 1, 1)
        self.assert_code(package([msg]), "BAD_POINTER")
        # Forward pointer.
        msg = dns_header(qd=1) + b"\xc0\x14" + struct.pack(">HH", 1, 1) + b"\0"
        self.assert_code(package([msg]), "BAD_POINTER")
        # Pointer beyond message.
        msg = dns_header(qd=1) + b"\xc0\xff" + struct.pack(">HH", 1, 1)
        self.assert_code(package([msg]), "BAD_POINTER")
        # Missing second pointer byte.
        msg = dns_header(qd=1) + b"\xc0"
        self.assert_code(package([msg]), "TRUNCATED")
        # Reserved label encodings.
        for b in (0x40, 0x80, 0xBF):
            msg = dns_header(qd=1) + bytes([b]) + b"\x00" + struct.pack(">HH", 1, 1)
            self.assert_code(package([msg]), "BAD_NAME")
        # Label declares more bytes than message.
        msg = dns_header(qd=1) + b"\x0aabc" + struct.pack(">HH", 1, 1)
        self.assert_code(package([msg]), "TRUNCATED")

    def test_long_expanded_name(self):
        # Four labels of 63 bytes plus root: 4*64+1 = 257 expanded wire bytes.
        labels = [b"a" * 63 for _ in range(4)]
        q = name(labels) + struct.pack(">HH", 1, 1)
        msg = dns_header(qd=1) + q
        self.assert_code(package([msg]), "NAME_TOO_LONG")
        # Exactly 255 is valid: three 63-byte labels + one 1-byte label + root.
        labels_ok = [b"a" * 63, b"b" * 63, b"c" * 63, b"d"]
        q = name(labels_ok) + struct.pack(">HH", 1, 1)
        msg = dns_header(qd=1) + q
        payload = self.assert_ok(package([msg]))
        self.assertEqual(payload["names"], 1)

    def test_pointer_chain_limit(self):
        # Place a 33-node backward pointer table in opaque unknown-type RDATA,
        # then enter the chain from an NS RDATA pointer.  The entry pointer
        # plus 33 table hops exceeds the allowed 32 jumps.
        q = name(["q"]) + struct.pack(">HH", 1, 1)
        table_owner = name(["table"])
        table_len = 1 + 33 * 2
        table_base = 12 + len(q) + len(table_owner) + 10
        root_abs = table_base
        node_abs = [table_base + 1 + 2 * i for i in range(33)]

        table = bytearray(b"\x00")  # final root at table RDATA offset 0
        for i in range(33):
            target = root_abs if i == 0 else node_abs[i - 1]
            table += bytes([0xC0 | (target >> 8), target & 0xFF])

        table_rr = rr(table_owner, 65000, rdata=bytes(table))
        prefix = dns_header(qd=1, an=2) + q + table_rr
        last_target = node_abs[-1]
        ns_rr = rr(name(["ns"]), 2,
                   rdata=bytes([0xC0 | (last_target >> 8),
                                last_target & 0xFF]))
        msg = prefix + ns_rr
        self.assert_code(package([msg]), "BAD_POINTER")

    def test_valid_record_types_and_counts(self):
        q = name(["www", "example", "com"]) + struct.pack(">HH", 1, 1)
        owner = name(["www", "example", "com"], pointer=12)
        a = rr(owner, 1, rdata=b"\x01\x02\x03\x04")
        aaaa = rr(name(["v6"]), 28, rdata=b"\x20" * 16)
        ns = rr(name(["ns"]), 2, rdata=name(["ns", "example", "com"]))
        cname = rr(name(["alias"]), 5, rdata=name(["target", "example", "com"]))
        ptr = rr(name([b"4", b"3", b"2", b"1", b"in-addr", b"arpa"]), 12,
                 rdata=name(["host", "example", "com"]))
        mx = rr(name(["mx"]), 15, rdata=struct.pack(">H", 10) + name(["mail", "example", "com"]))
        soa = rr(name(["soa"]), 6,
                 rdata=name(["ns", "example", "com"]) + name(["admin", "example", "com"]) + b"\0" * 20)
        txt = rr(name(["txt"]), 16, rdata=b"\x05hello\x05world")
        srv_target = name(["_sip", "_tcp", "example", "com"])
        srv = rr(name(["srv"]), 33,
                 rdata=struct.pack(">HHH", 10, 20, 5060) + srv_target)
        opt = rr(b"\x00", 41, rclass=1232, ttl=0,
                 rdata=struct.pack(">HH", 10, 0))
        msg = dns_header(qd=1, an=1, ns=5, ar=2) + q + a
        # Authority: NS plus CNAME/PTR/MX/SOA = five records.
        msg += ns + cname + ptr + mx + soa
        # Additional: TXT + SRV + OPT makes ar=3; adjust header.
        msg = bytearray(msg)
        msg[10:12] = struct.pack(">H", 3)
        msg += txt + srv + opt
        payload = self.assert_ok(package([bytes(msg)]))
        self.assertEqual(payload["questions"], 1)
        self.assertEqual(payload["records"], 1 + 5 + 3)
        # q1 + owners 9 (A, five Authority, TXT, SRV, OPT) + embedded 7 = 17.
        self.assertEqual(payload["names"], 17, payload)

    def test_bad_rdata_lengths(self):
        q = name(["x"]) + struct.pack(">HH", 1, 1)
        cases = [
            (1, b"\x01\x02\x03"),
            (28, b"\x01" * 15),
            (2, name(["a"]) + b"extra"),
            (5, b"\x00extra"),
            (12, b"\xc0\x0b"),  # pointer targets offset 11 inside DNS header
            (15, struct.pack(">H", 1) + name(["a"]) + b"x"),
            (6, name(["a"]) + name(["b"]) + b"\0" * 19),
            (16, b"\x03ab"),
            (16, b""),
            (33, struct.pack(">HHH", 1, 2, 3) + b"\x00extra"),
        ]
        for rtype, rdata in cases:
            owner = name(["o"])
            rec = rr(owner, rtype, rdata=rdata)
            msg = dns_header(qd=1, an=1) + q + rec
            code = "BAD_POINTER" if rtype == 12 and rdata == b"\xc0\x0b" else "BAD_RDATA"
            self.assert_code(package([msg]), code)

    def test_srv_compression_is_bad_rdata(self):
        q = name(["q"]) + struct.pack(">HH", 1, 1)
        # QNAME starts at 12 and is 4 bytes: 01 q 00 => offsets12-14, ends15.
        # Put a root name at offset? Build SRV RDATA target pointer to QNAME.
        target_ptr = b"\xc0\x0c"
        rdata = struct.pack(">HHH", 10, 20, 5060) + target_ptr
        rec = rr(name(["srv"]), 33, rdata=rdata)
        msg = dns_header(qd=1, an=1) + q + rec
        self.assert_code(package([msg]), "BAD_RDATA")

    def test_edns_rules(self):
        q = name(["q"]) + struct.pack(">HH", 1, 1)
        valid_opt = rr(b"\x00", 41, rclass=512, rdata=b"")
        # OPT in answer.
        msg = dns_header(qd=1, an=1) + q + valid_opt
        self.assert_code(package([msg]), "BAD_EDNS")
        # OPT in authority.
        msg = dns_header(qd=1, ns=1) + q + valid_opt
        self.assert_code(package([msg]), "BAD_EDNS")
        # Duplicate OPT in additional.
        msg = dns_header(qd=1, ar=2) + q + valid_opt + valid_opt
        self.assert_code(package([msg]), "BAD_EDNS")
        # UDP size too small.
        msg = dns_header(qd=1, ar=1) + q + rr(b"\x00", 41, rclass=511)
        self.assert_code(package([msg]), "BAD_EDNS")
        # Non-root OPT owner via pointer.
        opt = rr(b"\xc0\x0c", 41, rclass=1200)
        msg = dns_header(qd=1, ar=1) + q + opt
        self.assert_code(package([msg]), "BAD_EDNS")
        # Malformed option header / length.
        opt = rr(b"\x00", 41, rclass=1200, rdata=b"\x00\x0a\x00\x05ab")
        msg = dns_header(qd=1, ar=1) + q + opt
        self.assert_code(package([msg]), "BAD_EDNS")
        opt = rr(b"\x00", 41, rclass=1200, rdata=b"\x00\x0a\x00")
        msg = dns_header(qd=1, ar=1) + q + opt
        self.assert_code(package([msg]), "BAD_EDNS")

    def test_multi_packet_digest_and_crc(self):
        m1 = dns_header(qd=1) + name(["a"]) + struct.pack(">HH", 1, 1)
        m2 = dns_header(qd=1) + name(["b"]) + struct.pack(">HH", 1, 1)
        data = package([m1, m2])
        p1 = self.assert_ok(data)
        self.assertEqual((p1["packets"], p1["questions"], p1["names"]), (2, 2, 2))
        import hashlib
        h = 0xcbf29ce484222325
        for m in (m1, m2):
            for b in m:
                h ^= b
                h = (h * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
        self.assertEqual(p1["digest"], f"{h:016x}")

    def test_asan_binary_matches_release_on_corpus(self):
        if not (ROOT / "dnswire_asan").exists():
            self.skipTest("ASAN binary not built")
        cases = [
            package([dns_header(qd=1) + b"\xc0\x0c" + struct.pack(">HH", 1, 1)]),
            package([dns_header(qd=1) + name(["a"]) + struct.pack(">HH", 1, 1)]),
            package([dns_header(qd=1, ar=1) + name(["q"]) + struct.pack(">HH", 1, 1) +
                     rr(b"\x00", 41, rclass=1232, rdata=b"")]),
        ]
        for data in cases:
            rc1, p1, _ = self.run_binary("dnswire", data)
            rc2, p2, err = self.run_binary("dnswire_asan", data, timeout=10)
            self.assertEqual((rc1, p1), (rc2, p2), (p1, p2, err))


if __name__ == "__main__":
    unittest.main()
