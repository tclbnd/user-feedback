import json
import os
import random
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path


BIN = os.environ.get("ASNP_BIN", "./asnpack_asan")


def tlv(tag, content):
    n = len(content)
    if n < 128:
        length = bytes([n])
    else:
        encoded = n.to_bytes((n.bit_length() + 7) // 8, "big")
        length = bytes([0x80 | len(encoded)]) + encoded
    return bytes([tag]) + length + content


def rec(codec=0, reserved=0, raw=b"", comp=None, raw_len=None,
        comp_len=None, crc=None):
    if comp is None:
        comp = raw
    if raw_len is None:
        raw_len = len(raw)
    if comp_len is None:
        comp_len = len(comp)
    if crc is None:
        crc = zlib.crc32(raw) & 0xFFFFFFFF
    return struct.pack("<BBIII", codec, reserved, raw_len, comp_len, crc) + comp


def package(records, count=None, flags=0, magic=b"ASNP01\0\0"):
    if count is None:
        count = len(records)
    return magic + struct.pack("<II", count, flags) + b"".join(records)


def run_decode(data):
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "mal.asnp"
        p.write_bytes(data)
        r = subprocess.run([BIN, "decode", str(p)],
                           capture_output=True, text=True, timeout=20)
        try:
            parsed = json.loads(r.stdout)
        except json.JSONDecodeError:
            parsed = {"_stdout": r.stdout, "_stderr": r.stderr}
        return r, parsed


class AsanAsnPackTests(unittest.TestCase):
    def test_malformed_lz_backref_no_crash(self):
        # codec=1 with dist=500 > out_pos=0 (must return BAD_BITSTREAM cleanly under ASan)
        bad_comp = b"\x80\x01\xf4"
        pkg = package([rec(codec=1, raw_len=10, comp=bad_comp, crc=0)])
        r, out = run_decode(pkg)
        self.assertEqual(r.returncode, 1, (r.stdout, r.stderr))
        self.assertEqual(out["error"], "BAD_BITSTREAM", (r.stdout, r.stderr))

    def assert_error(self, data, code):
        r, out = run_decode(data)
        self.assertEqual(r.returncode, 1, (r.stdout, r.stderr))
        self.assertEqual(out.get("error"), code, (r.stdout, r.stderr))
        self.assertNotIn("AddressSanitizer", r.stderr)
        self.assertNotIn("runtime error:", r.stderr)

    def assert_ok(self, data, records=1):
        r, out = run_decode(data)
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(out["records"], records)
        self.assertNotIn("AddressSanitizer", r.stderr)
        self.assertNotIn("runtime error:", r.stderr)
        return out

    def test_container_error_classification(self):
        cases = [
            ("short header", b"ASNP01\0\0" + b"\0" * 4, "TRUNCATED"),
            ("bad magic", package([], count=1, magic=b"NOPE0000"), "BAD_MAGIC"),
            ("bad flags", package([], count=1, flags=1), "BAD_HEADER"),
            ("zero count", package([], count=0), "BAD_HEADER"),
            ("bad codec", package([rec(codec=2, raw=b"\0")]), "BAD_CODEC"),
            ("bad reserved", package([rec(reserved=1, raw=b"\0")]), "BAD_HEADER"),
            ("zero raw", package([rec(raw=b"", raw_len=0, comp=b"", crc=0)]), "BAD_DER"),
            ("raw bomb", package([rec(raw=b"", raw_len=4 * 1024 * 1024 + 1,
                                        comp=b"", crc=0)]), "BOMB_LIMIT"),
            ("zero comp", package([rec(codec=1, raw=b"\0", comp=b"", crc=0)]),
             "BAD_BITSTREAM"),
            ("uncompressed length mismatch",
             package([rec(codec=0, raw=b"\x01\x02", comp=b"\x01",
                           raw_len=2, comp_len=1, crc=0)]), "BAD_BITSTREAM"),
            ("comp bomb",
             package([rec(codec=1, raw=b"\0", comp=b"",
                          comp_len=8 * 1024 * 1024 + 1, crc=0)]), "BOMB_LIMIT"),
            ("uncompressed comp bomb",
             package([rec(codec=0, raw=b"\0", comp=b"",
                          raw_len=1, comp_len=8 * 1024 * 1024 + 1, crc=0)]),
             "BOMB_LIMIT"),
            ("outer payload truncated",
             package([rec(codec=1, raw=b"", comp=b"\x80",
                          raw_len=10, comp_len=10, crc=0)]), "TRUNCATED"),
            ("record header truncated", package([], count=1) + b"\0" * 5,
             "TRUNCATED"),
            ("trailing bytes", package([rec(raw=b"\x05\x00")]) + b"\x00",
             "TRAILING_DATA"),
            ("bad crc", package([rec(raw=b"\x05\x00", crc=123456789)]),
             "BAD_CRC"),
        ]
        for name, data, code in cases:
            with self.subTest(name=name):
                self.assert_error(data, code)

    def test_lz_error_classification_and_safety(self):
        cases = [
            ("distance zero", b"\x80\x00\x00", 3, "BAD_BITSTREAM"),
            ("distance above limit", b"\x80\x80\x01", 3, "BAD_BITSTREAM"),
            ("distance before output", b"\x00A\x80\x00\x02", 4, "BAD_BITSTREAM"),
            ("literal over output", b"\x7f" + b"A" * 128, 10, "BAD_BITSTREAM"),
            ("match over output", b"\x00X\xff\x00\x01", 5, "BAD_BITSTREAM"),
            ("truncated distance", b"\x80\x00", 3, "BAD_BITSTREAM"),
            ("short final output", b"\x00A", 2, "BAD_BITSTREAM"),
            ("input after output", b"\x00A\x00B", 1, "BAD_BITSTREAM"),
            ("far backward distance", b"\x80\x01\xf4", 10, "BAD_BITSTREAM"),
        ]
        for name, comp, raw_len, code in cases:
            with self.subTest(name=name):
                data = package([rec(codec=1, raw=b"", raw_len=raw_len,
                                    comp=comp, crc=0)])
                self.assert_error(data, code)

    def test_strict_der_error_classification(self):
        cases = [
            ("noncanonical boolean", b"\x01\x01\x02", "NON_CANONICAL"),
            ("boolean wrong length", b"\x01\x02\x00\x00", "BAD_DER"),
            ("constructed boolean", b"\x21\x01\xff", "NON_CANONICAL"),
            ("constructed integer", b"\x22\x01\x2a", "NON_CANONICAL"),
            ("constructed bit string", b"\x23\x01\x00", "NON_CANONICAL"),
            ("constructed octet string", b"\x24\x01A", "NON_CANONICAL"),
            ("constructed null", b"\x25\x00", "NON_CANONICAL"),
            ("constructed oid", b"\x26\x01\x2a", "NON_CANONICAL"),
            ("constructed utf8", b"\x2c\x01A", "NON_CANONICAL"),
            ("sequence without constructed bit", b"\x10\x00", "BAD_DER"),
            ("set without constructed bit", b"\x11\x00", "BAD_DER"),
            ("primitive context tag", b"\x80\x00", "BAD_DER"),
            ("unknown universal tag", b"\x00\x00", "BAD_DER"),
            ("high tag number", b"\x1f\x00", "BAD_DER"),
            ("unknown constructed tag", b"\x20\x00", "BAD_DER"),
            ("indefinite length", b"\x30\x80", "NON_CANONICAL"),
            ("length form too long", b"\x30\x85" + b"\0" * 5, "BAD_DER"),
            ("length octets truncated", b"\x30\x82\x01", "BAD_DER"),
            ("length leading zero", b"\x30\x82\x00\x00", "NON_CANONICAL"),
            ("long form below 128", b"\x30\x81\x7f", "NON_CANONICAL"),
            ("length beyond parent", b"\x30\x81\x80", "BAD_DER"),
            ("short length beyond parent", b"\x30\x05", "BAD_DER"),
            ("trailing DER bytes", b"\x05\x00\x00", "BAD_DER"),
            ("integer empty", b"\x02\x00", "BAD_DER"),
            ("integer redundant zero", b"\x02\x02\x00\x7f", "NON_CANONICAL"),
            ("integer redundant ff", b"\x02\x02\xff\x80", "NON_CANONICAL"),
            ("bit string empty", b"\x03\x00", "BAD_DER"),
            ("bit unused too large", b"\x03\x01\x08", "BAD_DER"),
            ("bit one-byte unused nonzero", b"\x03\x01\x01", "BAD_DER"),
            ("bit uncleared tail", b"\x03\x02\x01\x01", "NON_CANONICAL"),
            ("bit uncleared tail three", b"\x03\x02\x03\x07", "NON_CANONICAL"),
            ("null nonempty", b"\x05\x01\x00", "BAD_DER"),
            ("oid empty", b"\x06\x00", "BAD_DER"),
            ("oid unterminated", b"\x06\x01\x80", "BAD_DER"),
            ("oid leading continuation zero", b"\x06\x02\x80\x2a",
             "NON_CANONICAL"),
            ("oid too many high continuation bytes",
             b"\x06\x0a" + b"\x81" * 9 + b"\x01", "BAD_DER"),
            ("utf8 bad continuation", b"\x0c\x02\xc3A", "BAD_DER"),
            ("utf8 overlong two", b"\x0c\x01\xc0", "BAD_DER"),
            ("utf8 overlong three", b"\x0c\x03\xe0\x80\x80", "BAD_DER"),
            ("utf8 surrogate", b"\x0c\x03\xed\xa0\x80", "BAD_DER"),
            ("utf8 above maximum", b"\x0c\x04\xf4\x90\x80\x80", "BAD_DER"),
            ("utf8 truncated four", b"\x0c\x03\xf0\x9f\x92", "BAD_DER"),
            ("utf8 invalid lead", b"\x0c\x01\xff", "BAD_DER"),
            ("set descending boolean values",
             bytes.fromhex("31060101ff010100"), "NON_CANONICAL"),
            ("set descending tags",
             bytes.fromhex("31060201000101ff"), "NON_CANONICAL"),
            ("set descending lengths",
             bytes.fromhex("310704024142040141"), "NON_CANONICAL"),
        ]
        for name, der, code in cases:
            with self.subTest(name=name):
                self.assert_error(package([rec(raw=der)]), code)

    def test_valid_der_variants(self):
        valid = [
            bytes.fromhex("30080101ff02012a0500"),
            b"\xa0\x03\x01\x01\xff",
            b"\x01\x01\x00",
            b"\x02\x02\x00\x80",
            b"\x02\x01\x80",
            b"\x03\x02\x01\x02",
            b"\x03\x02\x03\xf8",
            b"\x03\x01\x00",
            b"\x04\x04ABCD",
            b"\x05\x00",
            b"\x06\x01\x2a",
            bytes.fromhex("06062a864886f70d"),
            b"\x0c\x05caf\xc3\xa9",
            bytes.fromhex("31060101000101ff"),
            bytes.fromhex("31060101ff020100"),
            bytes.fromhex("310704014104024142"),
            b"\xa3\x05\x04\x03abc",
        ]
        for der in valid:
            with self.subTest(der=der.hex()):
                out = self.assert_ok(package([rec(raw=der)]))
                self.assertGreaterEqual(out["nodes"], 1)

    def test_depth_limit_boundary(self):
        deep32 = b"\x30\x00"
        for _ in range(31):
            deep32 = tlv(0x30, deep32)
        out = self.assert_ok(package([rec(raw=deep32)]))
        self.assertEqual(out["nodes"], 32)

        deep33 = b"\x30\x00"
        for _ in range(32):
            deep33 = tlv(0x30, deep33)
        self.assert_error(package([rec(raw=deep33)]), "DEPTH_LIMIT")

    def test_deterministic_fuzz_has_no_native_diagnostics(self):
        rng = random.Random(0xA5A52026)
        codes = {
            "TRUNCATED", "BAD_MAGIC", "BAD_HEADER", "BAD_CODEC",
            "BOMB_LIMIT", "BAD_BITSTREAM", "BAD_CRC", "BAD_DER",
            "NON_CANONICAL", "DEPTH_LIMIT", "TRAILING_DATA", "IO_ERROR",
        }
        valid_der = bytes.fromhex("30080101ff02012a0500")
        base_pkg = package([rec(raw=valid_der)])

        for iteration in range(160):
            kind = iteration % 4
            if kind == 0:
                data = bytearray()
                if rng.random() < 0.82:
                    data += b"ASNP01\0\0"
                else:
                    data += bytes(rng.randrange(256) for _ in range(8))
                data += struct.pack(
                    "<II",
                    rng.choice([0, 1, 2, 3, rng.randrange(0, 5)]),
                    rng.choice([0, 0, 0, 1, rng.randrange(0, 1 << 32)]),
                )
                for _ in range(rng.randrange(0, 4)):
                    payload_len = rng.randrange(0, 90)
                    payload = bytes(rng.randrange(256) for _ in range(payload_len))
                    data += struct.pack(
                        "<BBIII",
                        rng.choice([0, 0, 1, 2, 255]),
                        rng.choice([0, 0, 1, 255]),
                        rng.choice([0, 1, 2, 3, 10, 128, rng.randrange(0, 200)]),
                        rng.choice([0, 1, 2, 3, 10, 128, rng.randrange(0, 200)]),
                        rng.randrange(1 << 32),
                    ) + payload
                if rng.random() < 0.3:
                    data += bytes(rng.randrange(256) for _ in range(rng.randrange(1, 8)))
                data = bytes(data)
            elif kind == 1:
                data = bytearray(base_pkg)
                for _ in range(rng.randrange(1, 8)):
                    pos = rng.randrange(len(data))
                    data[pos] = rng.randrange(256)
                if rng.random() < 0.5:
                    del data[rng.randrange(len(data))]
                data = bytes(data)
            elif kind == 2:
                comp = bytearray()
                for _ in range(rng.randrange(1, 12)):
                    tag = rng.randrange(256)
                    comp.append(tag)
                    if tag < 0x80:
                        comp += bytes(rng.randrange(256)
                                      for _ in range(min(tag + 1, rng.randrange(0, 140))))
                    else:
                        comp += bytes(rng.randrange(256) for _ in range(2))
                data = package([rec(
                    codec=1, raw=b"",
                    raw_len=rng.choice([0, 1, 2, 3, 10, 128, 130, 1000]),
                    comp=bytes(comp), crc=0)])
            else:
                der = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 80)))
                data = package([rec(raw=der)])

            r, out = run_decode(data)
            self.assertNotIn("AddressSanitizer", r.stderr,
                             (iteration, data.hex(), r.stdout, r.stderr))
            self.assertNotIn("runtime error:", r.stderr,
                             (iteration, data.hex(), r.stdout, r.stderr))
            if r.returncode == 1:
                self.assertIn(out.get("error"), codes,
                              (iteration, data.hex(), r.stdout, r.stderr))
            else:
                self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))

    def test_valid_literal_and_overlap_compression(self):
        der = bytes.fromhex("30080101ff02012a0500")
        literal_lz = bytes([len(der) - 1]) + der
        out = self.assert_ok(package([rec(codec=1, raw=der, comp=literal_lz)]))
        self.assertEqual(out["records"], 1)
        self.assertEqual(out["nodes"], 4)
        self.assertEqual(out["raw_bytes"], len(der))

        plain = self.assert_ok(package([rec(raw=der)]))
        self.assertEqual(out["digest"], plain["digest"])

        overlap_der = bytes([0x04, 0x04, 0x41, 0x41, 0x41, 0x41])
        overlap_lz = bytes([0x02, 0x04, 0x04, 0x41, 0x80, 0x00, 0x01])
        out2 = self.assert_ok(package([rec(codec=1, raw=overlap_der,
                                           comp=overlap_lz)]))
        self.assertEqual(out2["nodes"], 1)
        self.assertEqual(out2["raw_bytes"], len(overlap_der))


if __name__ == "__main__":
    unittest.main()
