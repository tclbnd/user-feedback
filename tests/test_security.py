import json
import os
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path(os.environ.get("WASMCHK_BIN", "./wasmchk")).resolve()

FNV_OFFSET = 0xcbf29ce484222325
FNV_PRIME = 0x100000001b3
FNV_MASK = (1 << 64) - 1


def uleb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            return bytes(out)


def sec(sid, body):
    return bytes([sid]) + uleb(len(body)) + body


def fnv_bytes(h, data):
    for b in data:
        h = ((h ^ b) * FNV_PRIME) & FNV_MASK
    return h


def zdata_section(raw, comp=None, raw_len=None, comp_len=None, crc=None, name=b"zdata"):
    if comp is None:
        comp = bytes([len(raw) - 1]) + raw if raw else b""
    if raw_len is None:
        raw_len = len(raw)
    if comp_len is None:
        comp_len = len(comp)
    if crc is None:
        crc = zlib.crc32(raw) & 0xFFFFFFFF
    payload = uleb(len(name)) + name + struct.pack("<III", raw_len, comp_len, crc) + comp
    return sec(0, payload)


def minimal_module(z=None, include_standard=True):
    parts = [b"\x00asm\x01\x00\x00\x00"]
    if include_standard:
        t = sec(1, uleb(1) + b"\x60\x00\x01\x7f")
        f = sec(3, uleb(1) + uleb(0))
        m = sec(5, uleb(1) + b"\x01" + uleb(1) + uleb(2))
        e = sec(7, uleb(1) + uleb(3) + b"run\x00" + uleb(0))
        body = b"\x00\x41\x2a\x0b"
        c = sec(10, uleb(1) + uleb(len(body)) + body)
        parts.extend([t, f, m, e, c])
    if z is not None:
        parts.append(z)
    return b"".join(parts)


class WasmChkSecurityTests(unittest.TestCase):
    def run_module(self, data, bin_path=BIN):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "module.wasm"
            p.write_bytes(data)
            r = subprocess.run([str(bin_path), "verify", str(p)],
                               capture_output=True, text=True)
            try:
                payload = json.loads(r.stdout)
            except json.JSONDecodeError:
                payload = {"_raw": r.stdout, "_stderr": r.stderr}
            return r.returncode, payload, r.stderr

    def expect_error(self, data, code):
        rc, payload, stderr = self.run_module(data)
        self.assertEqual(rc, 1, (code, payload, stderr))
        self.assertEqual(payload.get("error"), code, (code, payload, stderr))
        self.assertEqual(stderr, "")

    def expect_ok(self, data):
        rc, payload, stderr = self.run_module(data)
        self.assertEqual(rc, 0, (payload, stderr))
        self.assertTrue(payload["ok"], payload)
        return payload

    def test_header_codes(self):
        self.expect_error(b"", "TRUNCATED")
        self.expect_error(b"\x00asm\x01\x00", "TRUNCATED")
        self.expect_error(b"NOPE\x01\x00\x00\x00", "BAD_MAGIC")
        self.expect_error(b"\x00asm\x02\x00\x00\x00", "BAD_VERSION")

    def test_leb_canonical_and_overflow(self):
        base = b"\x00asm\x01\x00\x00\x00"
        # Section size 0 encoded non-canonically as 80 00.
        self.expect_error(base + b"\x01\x80\x00", "NON_CANONICAL")
        # Type count zero encoded as 80 00.
        bad_type = sec(1, b"\x80\x00")
        self.expect_error(base + bad_type, "NON_CANONICAL")
        # Five-byte u32 overflow: fifth byte has payload beyond low four bits.
        self.expect_error(base + b"\x01" + b"\x80\x80\x80\x80\x10", "BAD_LEB128")
        # Fifth byte still has continuation bit.
        self.expect_error(base + b"\x01" + b"\x80\x80\x80\x80\x80", "BAD_LEB128")
        # LEB truncated inside section size.
        self.expect_error(base + b"\x01\x80", "BAD_LEB128")

    def test_section_order_and_unknown_id(self):
        base = b"\x00asm\x01\x00\x00\x00"
        type_sec = sec(1, uleb(0))
        func_sec = sec(3, uleb(0))
        self.expect_error(base + sec(9, b""), "BAD_SECTION")
        self.expect_error(base + func_sec + type_sec, "BAD_SECTION_ORDER")
        self.expect_error(base + type_sec + type_sec, "BAD_SECTION_ORDER")
        # Custom sections may appear around standards and repeatedly.
        custom = sec(0, uleb(3) + b"abc" + b"payload")
        self.expect_ok(base + custom + type_sec + custom)

    def test_type_validation(self):
        base = b"\x00asm\x01\x00\x00\x00"
        self.expect_error(base + sec(1, uleb(1) + b"\x61"), "BAD_TYPE")
        self.expect_error(base + sec(1, uleb(1) + b"\x60\x01\x7b"), "BAD_TYPE")
        self.expect_error(base + sec(1, uleb(1) + b"\x60\x00\x01\x7b"), "BAD_TYPE")
        self.expect_error(base + sec(1, uleb(65537)), "BAD_TYPE")
        good = sec(1, uleb(2) + b"\x60\x02\x7f\x7e\x01\x7c" +
                   b"\x60\x00\x00")
        self.expect_ok(base + good)

    def test_function_type_index(self):
        base = b"\x00asm\x01\x00\x00\x00"
        self.expect_error(base + sec(3, uleb(1) + uleb(0)), "BAD_INDEX")
        t = sec(1, uleb(1) + b"\x60\x00\x00")
        self.expect_error(base + t + sec(3, uleb(1) + uleb(1)), "BAD_INDEX")
        self.expect_ok(base + t + sec(3, uleb(1) + uleb(0)) +
                        sec(10, uleb(1) + uleb(2) + b"\x00\x0b"))

    def test_memory_limits(self):
        base = b"\x00asm\x01\x00\x00\x00"
        self.expect_error(base + sec(5, uleb(2)), "BAD_LIMITS")
        self.expect_error(base + sec(5, uleb(1) + b"\x02" + uleb(1)), "BAD_LIMITS")
        self.expect_error(base + sec(5, uleb(1) + b"\x00" + uleb(65537)), "BAD_LIMITS")
        self.expect_error(base + sec(5, uleb(1) + b"\x01" + uleb(2) + uleb(1)), "BAD_LIMITS")
        self.expect_error(base + sec(5, uleb(1) + b"\x01" + uleb(65536) + uleb(65535)),
                          "BAD_LIMITS")
        self.expect_ok(base + sec(5, uleb(1) + b"\x01" + uleb(65536) + uleb(65536)))

    def test_export_names_utf8_duplicates_and_indexes(self):
        base = b"\x00asm\x01\x00\x00\x00"
        t = sec(1, uleb(1) + b"\x60\x00\x00")
        f = sec(3, uleb(1) + uleb(0))
        m = sec(5, uleb(1) + b"\x00" + uleb(1))
        code = sec(10, uleb(1) + uleb(2) + b"\x00\x0b")

        def export(name, kind=0, idx=0, count=1):
            body = uleb(count)
            for _ in range(count):
                body += uleb(len(name)) + name + bytes([kind]) + uleb(idx)
            return sec(7, body)

        self.expect_error(base + t + f + m + export(b"") , "BAD_EXPORT")
        self.expect_error(base + t + f + m + export(b"a" * 256), "BAD_EXPORT")
        self.expect_error(base + t + f + m + export(b"\xff"), "BAD_EXPORT")
        self.expect_error(base + t + f + m + export(b"\xc0\x80"), "BAD_EXPORT")
        self.expect_error(base + t + f + m + export(b"\xed\xa0\x80"), "BAD_EXPORT")
        self.expect_error(base + t + f + m + export(b"x", kind=3), "BAD_EXPORT")
        self.expect_error(base + t + f + m + export(b"x", kind=0, idx=1), "BAD_INDEX")
        self.expect_error(base + t + f + m + export(b"mem", kind=2, idx=1), "BAD_INDEX")
        self.expect_error(base + t + f + m + export(b"same", count=2),
                          "DUPLICATE_EXPORT")
        # Case-sensitive byte comparison in one Export section.
        e_body = uleb(2) + uleb(4) + b"Same\x00" + uleb(0) + uleb(4) + b"same\x00" + uleb(0)
        self.expect_ok(base + t + f + m + sec(7, e_body) + code)

    def test_code_matching_and_bodies(self):
        base = b"\x00asm\x01\x00\x00\x00"
        t = sec(1, uleb(1) + b"\x60\x00\x00")
        f0 = sec(3, uleb(0))
        f1 = sec(3, uleb(1) + uleb(0))
        self.expect_error(base + t + f1, "FUNC_BODY_MISMATCH")
        self.expect_error(base + t + f0 + sec(10, uleb(1) + uleb(2) + b"\x00\x0b"),
                          "FUNC_BODY_MISMATCH")
        self.expect_error(base + t + f1 + sec(10, uleb(1) + uleb(1) + b"\x00"),
                          "BAD_CODE")
        self.expect_error(base + t + f1 + sec(10, uleb(1) + uleb(1) + b"\x00\x00"),
                          "BAD_CODE")
        self.expect_error(base + t + f1 + sec(10, uleb(1) + uleb(3) + b"\x01\x00\x7b"),
                          "BAD_CODE")
        self.expect_error(base + t + f1 + sec(10, uleb(1) + uleb(2) + b"\x01\x80"),
                          "BAD_LEB128")
        self.expect_ok(base + t + f1 + sec(10, uleb(1) + uleb(2) + b"\x00\x0b"))

    def test_zdata_valid_overlap_and_digest(self):
        raw = b"abcdefgh" * 100
        comp = bytearray()
        comp.append(7)
        comp += b"abcdefgh"
        # dist=8, length=10 with overlap; tag low7=7 -> mlen=10.
        comp += bytes([0x87, 0, 8])
        comp += bytes([0x87, 0, 8])
        comp += bytes([0x87, 0, 8])
        # Produce exactly 800 bytes: initial 8 + 3*? Each match mlen10 => 38 only.
        # Build a proper repeated stream below instead.
        raw = (b"abcdefgh" * 100)[:800]
        comp = bytes([7]) + b"abcdefgh"
        emitted = 8
        while emitted < len(raw):
            mlen = min(130, len(raw) - emitted)
            if mlen >= 3:
                comp += bytes([0x80 | (mlen - 3), 0, 8])
            else:
                comp += bytes([mlen - 1]) + raw[emitted:emitted + mlen]
            emitted += mlen
        z = zdata_section(raw, bytes(comp))
        payload = self.expect_ok(minimal_module(z=z, include_standard=False))
        self.assertEqual(payload["zdata_bytes"], len(raw))
        # Independent FNV over header plus sid and decompressed data.
        h = fnv_bytes(FNV_OFFSET, b"\x00asm\x01\x00\x00\x00")
        h = fnv_bytes(h, b"\x00")
        h = fnv_bytes(h, raw)
        self.assertEqual(int(payload["digest"], 16), h)

    def test_full_module_digest_reference(self):
        header = b"\x00asm\x01\x00\x00\x00"
        t_body = uleb(1) + b"\x60\x00\x01\x7f"
        f_body = uleb(1) + uleb(0)
        m_body = uleb(1) + b"\x01" + uleb(1) + uleb(2)
        e_body = uleb(1) + uleb(3) + b"run\x00" + uleb(0)
        code_body_bytes = b"\x00\x41\x2a\x0b"
        c_body = uleb(1) + uleb(len(code_body_bytes)) + code_body_bytes
        raw = b"hellohello"
        comp = bytes([4]) + b"hello" + bytes([0x82, 0, 5])
        z = zdata_section(raw, comp)

        module = header + sec(1, t_body) + sec(3, f_body) + sec(5, m_body) + \
            sec(7, e_body) + sec(10, c_body) + z
        payload = self.expect_ok(module)

        h = fnv_bytes(FNV_OFFSET, header)
        for sid, body in [(1, t_body), (3, f_body), (5, m_body), (7, e_body), (10, c_body)]:
            h = fnv_bytes(h, bytes([sid]))
            h = fnv_bytes(h, body)
        h = fnv_bytes(h, b"\x00")
        h = fnv_bytes(h, raw)
        self.assertEqual(int(payload["digest"], 16), h)
        self.assertEqual(payload["digest"], "77482fa1d9e6c808")

    def test_zdata_malformed_boundaries(self):
        base = b"\x00asm\x01\x00\x00\x00"
        raw = b"hellohello"
        good_comp = bytes([4]) + b"hello" + bytes([0x82, 0, 5])

        def z_with(**kw):
            return base + zdata_section(raw, good_comp, **kw)

        self.expect_error(z_with(raw_len=5), "BAD_BITSTREAM")
        self.expect_error(z_with(comp_len=len(good_comp) + 1), "BAD_BITSTREAM")
        self.expect_error(z_with(crc=0), "BAD_CRC")
        # Zero distance.
        bad = bytes([4]) + b"hello" + bytes([0x82, 0, 0])
        self.expect_error(base + zdata_section(raw, bad), "BAD_BITSTREAM")
        # Distance beyond window.
        bad = bytes([4]) + b"hello" + bytes([0x82, 0x80, 0x00])
        self.expect_error(base + zdata_section(raw, bad), "BAD_BITSTREAM")
        # Distance beyond output position.
        bad = bytes([4]) + b"hello" + bytes([0x82, 0, 9])
        self.expect_error(base + zdata_section(raw, bad), "BAD_BITSTREAM")
        # Truncated distance.
        bad = bytes([4]) + b"hello" + bytes([0x82, 0])
        self.expect_error(base + zdata_section(raw, bad, comp_len=len(bad)),
                          "BAD_BITSTREAM")
        # Trailing redundant input byte after complete stream.
        bad = good_comp + b"\x00"
        self.expect_error(base + zdata_section(raw, bad, comp_len=len(bad)),
                          "BAD_BITSTREAM")
        # Output exceeds declared raw_len.
        self.expect_error(base + zdata_section(raw, good_comp, raw_len=9),
                          "BAD_BITSTREAM")

    def test_zdata_bomb_limits(self):
        base = b"\x00asm\x01\x00\x00\x00"
        self.expect_error(base + zdata_section(b"", raw_len=4 * 1024 * 1024 + 1,
                                               comp=b""), "BOMB_LIMIT")
        self.expect_error(base + zdata_section(b"", comp_len=8 * 1024 * 1024 + 1,
                                               comp=b""), "BOMB_LIMIT")
        # Sixteen valid 4 MiB sections exactly fill the 64 MiB cumulative
        # allowance; the seventeenth must be rejected before decompression.
        pattern64 = bytes((k * 5) & 0xFF for k in range(64))
        raw4 = pattern64 * (4 * 1024 * 1024 // 64)
        comp4 = bytearray([63]) + pattern64
        pos = 64
        while pos < len(raw4):
            match_len = min(130, len(raw4) - pos)
            comp4.append(0x80 | (match_len - 3))
            comp4 += b"\x00\x40"
            pos += match_len
        z4 = zdata_section(raw4, bytes(comp4))
        self.expect_error(base + z4 * 17, "BOMB_LIMIT")

    def test_section_residual_bytes_rejected(self):
        base = b"\x00asm\x01\x00\x00\x00"
        # Type count zero claims the whole payload, but one trailing byte exists.
        body = uleb(0) + b"\x00"
        self.expect_error(base + sec(1, body), "BAD_SECTION")
        # Custom name valid but declared section has trailing unparsed? Custom
        # skips it, so arbitrary payload is legal.
        self.expect_ok(base + sec(0, uleb(1) + b"x" + b"trailing"))


if __name__ == "__main__":
    unittest.main()
