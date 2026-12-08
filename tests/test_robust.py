"""Comprehensive BCZ2 strict-decoder regression catalog.

Covers the 60+ malformed-input classes from README.md plus valid deep /
multi-frame / LZ cases. Every rejection must exit 1 with the exact spec error
code on both the optimized and the ASan+UBSan build (no sanitizer output,
no signal death).
"""
import json
import os
import random
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp"
TMP.mkdir(exist_ok=True)
tempfile.tempdir = str(TMP)

BIN = ROOT / "bencodez"
ASAN_BIN = ROOT / "bencodez_asan"

ASAN_ENV = dict(os.environ)
ASAN_ENV["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=1"

MAX_NODES = 65536


def crc32(b: bytes) -> int:
    return zlib.crc32(b) & 0xFFFFFFFF


def make_header(frames=1, flags=0, count=None, max_nodes=MAX_NODES,
                 reserved=0, magic=b"BCZ2", version=2, crc=None):
    """Build a 24-byte file header; crc defaults to the correct IEEE CRC."""
    n = frames if count is None else count
    prefix = struct.pack("<4sHHIII", magic, version, flags, n, max_nodes, reserved)
    if crc is None:
        crc = crc32(prefix)
    return prefix + struct.pack("<I", crc)


def make_frame(body=b"", codec=0, flags=0, comp=None, ulen=None, clen=None,
               fcrc=None, magic=b"BFRM", reserved=0, crc_payload=None):
    """Build a 20-byte frame header + payload.

    For codec 0 body is the raw payload. For codec 1 pass comp= the LZ
    stream and body= the expected decompressed bytes (used for the CRC).
    """
    if comp is None:
        comp = body
    if ulen is None:
        ulen = len(body)
    if clen is None:
        clen = len(comp)
    if fcrc is None:
        fcrc = crc32(crc_payload if crc_payload is not None else body)
    hdr = struct.pack("<4sHHIII", magic, codec, reserved, clen, ulen, fcrc)
    return hdr + comp


def container(frames, **hdr_kw):
    return make_header(len(frames), **hdr_kw) + b"".join(frames)


def lz_encode_literals(data: bytes) -> bytes:
    """Valid LZ stream using only literal flags (groups of up to 8)."""
    out = bytearray()
    i = 0
    while i < len(data):
        chunk = data[i:i + 8]
        out.append(0x00)  # all eight flags = 0 (literal)
        out.extend(chunk)
        i += 8
    return bytes(out)


def lz_encode(data: bytes) -> bytes:
    """Greedy LZ77 encoder matching the decoder token layout."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        ctrl_pos = len(out)
        out.append(0)
        ctrl = 0
        bit = 0
        while bit < 8 and i < n:
            best_len = 0
            best_dist = 0
            max_dist = min(i, 4096)
            for dist in range(1, max_dist + 1):
                length = 0
                while (i + length < n and length < 18 and
                       data[i - dist + length] == data[i + length]):
                    length += 1
                if length >= 3 and length > best_len:
                    best_len = length
                    best_dist = dist
                    if length == 18:
                        break
            if best_len >= 3:
                token = ((best_dist - 1) << 4) | (best_len - 3)
                out.append(token & 0xFF)
                out.append((token >> 8) & 0xFF)
                ctrl |= 1 << bit
                i += best_len
            else:
                out.append(data[i])
                i += 1
            bit += 1
        out[ctrl_pos] = ctrl
    return bytes(out)


GOOD_BODY = b"d3:agei42e4:name5:alicee"   # 5 nodes
GOOD_FRAME = make_frame(GOOD_BODY)
GOOD_CONTAINER = container([GOOD_FRAME])

# Hand-built LZ stream for output b"abcabc": ctrl=0x08 (bits 0-2 literals,
# bit 3 match), literals a b c, token dist=3 len=3 -> 0x0020 LE.
LZ_ABCABC = bytes([0x08, ord('a'), ord('b'), ord('c'), 0x20, 0x00])
LZ_ABCABC_BODY = b"abcabc"


class BCZTestCase(unittest.TestCase):
    binary = BIN
    label = "release"

    def run_decode(self, data: bytes, name="case.bcz", env=None):
        td = tempfile.mkdtemp(dir=str(TMP))
        try:
            p = Path(td) / name
            p.write_bytes(data)
            return subprocess.run([str(self.binary), "decode", str(p)],
                                  capture_output=True, text=True, env=env)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def assert_reject_code(self, data: bytes, code: str, name: str):
        r = self.run_decode(data, name + ".bcz")
        self.assertEqual(
            r.returncode, 1,
            f"[{self.label}:{name}] expected rc=1 got {r.returncode} "
            f"stdout={r.stdout!r} stderr={r.stderr[:400]!r}")
        self.assertNotIn("Sanitizer", r.stderr,
                         f"[{self.label}:{name}] sanitizer report: {r.stderr[:800]}")
        self.assertNotIn("runtime error:", r.stderr,
                         f"[{self.label}:{name}] UBSan report: {r.stderr[:800]}")
        try:
            doc = json.loads(r.stdout)
        except Exception as exc:  # pragma: no cover
            self.fail(f"[{self.label}:{name}] non-JSON stdout {r.stdout!r}: {exc}")
        self.assertFalse(doc.get("ok"), f"[{self.label}:{name}] unexpectedly ok: {doc}")
        self.assertEqual(doc.get("error"), code,
                         f"[{self.label}:{name}] expected {code}, got {doc.get('error')} "
                         f"stderr={r.stderr[:300]}")

    def assert_accept(self, data: bytes, frames=1, nodes=None, name="ok"):
        r = self.run_decode(data, name + ".bcz")
        self.assertEqual(r.returncode, 0,
                         f"[{self.label}:{name}] expected rc=0: {r.stdout!r} {r.stderr[:600]!r}")
        self.assertNotIn("Sanitizer", r.stderr, r.stderr[:800])
        doc = json.loads(r.stdout)
        self.assertTrue(doc["ok"], doc)
        self.assertEqual(doc["frames"], frames, doc)
        if nodes is not None:
            self.assertEqual(doc["nodes"], nodes, doc)
        self.assertRegex(doc["digest"], r"^[0-9a-f]{16}$")
        return doc


class TestReleaseCatalog(BCZTestCase):
    binary = BIN
    label = "release"

    # ---- A. file header -------------------------------------------------
    def test_01_header_cases(self):
        cases = [
            ("bad_magic", container([GOOD_FRAME], magic=b"NOPE"), "BAD_MAGIC"),
            ("bad_version_1", container([GOOD_FRAME], version=1), "BAD_VERSION"),
            ("bad_version_3", container([GOOD_FRAME], version=3), "BAD_VERSION"),
            ("bad_flags_bit1", container([GOOD_FRAME], flags=0x0002), "BAD_FLAGS"),
            ("bad_flags_ffff", container([GOOD_FRAME], flags=0xFFFF), "BAD_FLAGS"),
            ("frame_count_zero", container([GOOD_FRAME], count=0), "BAD_HEADER"),
            ("frame_count_over", container([GOOD_FRAME], count=4097), "BAD_HEADER"),
            ("max_nodes_zero", container([GOOD_FRAME], max_nodes=0), "BAD_HEADER"),
            ("max_nodes_over", container([GOOD_FRAME], max_nodes=65537), "BAD_HEADER"),
            ("reserved_nonzero", container([GOOD_FRAME], reserved=1), "BAD_HEADER"),
            ("hdr_crc_corrupt", GOOD_CONTAINER[:20] + bytes([GOOD_CONTAINER[20] ^ 0xFF]) + GOOD_CONTAINER[21:], "BAD_CRC"),
            ("file_empty", b"", "TRUNCATED"),
            ("file_10_bytes", GOOD_CONTAINER[:10], "TRUNCATED"),
            ("file_23_bytes", GOOD_CONTAINER[:23], "TRUNCATED"),
            ("trailing_one_byte", GOOD_CONTAINER + b"X", "TRAILING_DATA"),
            ("trailing_zero_bytes", GOOD_CONTAINER + b"\x00\x00\x00", "TRAILING_DATA"),
        ]
        for name, data, code in cases:
            with self.subTest(name=name):
                self.assert_reject_code(data, code, name)

    # ---- B. frame header / boundaries -----------------------------------
    def test_02_frame_cases(self):
        bad_magic_frame = make_frame(GOOD_BODY, magic=b"XXXX")
        codec2_frame = make_frame(GOOD_BODY, codec=2)
        lz_lit = lz_encode_literals(GOOD_BODY)
        lz_no_flag_frame = make_frame(GOOD_BODY, codec=1, comp=lz_lit,
                                      ulen=len(GOOD_BODY), fcrc=crc32(GOOD_BODY))
        reserved_frame = make_frame(GOOD_BODY, reserved=7)
        # clen=0
        clen0 = struct.pack("<4sHHIII", b"BFRM", 0, 0, 0, 10, crc32(b"x" * 10)) + b""
        # ulen=0
        ulen0 = struct.pack("<4sHHIII", b"BFRM", 0, 0, 10, 0, 0) + b"0123456789"
        # lengths above 1 MiB
        clen_big = struct.pack("<4sHHIII", b"BFRM", 0, 0, 1048577, 1048577, 0)
        ulen_big = struct.pack("<4sHHIII", b"BFRM", 0, 0, 10, 1048577, 0) + b"0123456789"
        # raw comp_len != uncomp_len
        raw_mismatch = struct.pack("<4sHHIII", b"BFRM", 0, 0, 10, 5, crc32(b"12345")) + b"0123456789"
        # bomb ratio: ulen=5000 > clen*32=3200
        bomb = struct.pack("<4sHHIII", b"BFRM", 1, 0, 100, 5000, 0) + b"\x00" * 100
        # truncated frame header (only 10 of 20 bytes)
        trunc_fh = make_header(1) + GOOD_CONTAINER[24:24 + 10]
        # declared payload 100 but only 30 present
        trunc_pay = (make_header(1) +
                     struct.pack("<4sHHIII", b"BFRM", 0, 0, 100, 100, 0) +
                     b"x" * 30)
        # corrupted payload crc (flip last payload byte)
        crc_bad = bytearray(GOOD_CONTAINER)
        crc_bad[-1] ^= 0xFF
        cases = [
            ("bad_frame_magic", container([bad_magic_frame]), "BAD_FRAME_MAGIC"),
            ("bad_codec_value", container([codec2_frame]), "BAD_CODEC"),
            ("lz_without_flag", make_header(1, flags=0) + lz_no_flag_frame, "BAD_CODEC"),
            ("frame_reserved", container([reserved_frame]), "BAD_FRAME_HEADER"),
            ("clen_zero", container([clen0]), "BAD_LENGTH"),
            ("ulen_zero", container([ulen0]), "BAD_LENGTH"),
            ("clen_over_1m", container([clen_big]), "BAD_LENGTH"),
            ("ulen_over_1m", container([ulen_big]), "BAD_LENGTH"),
            ("raw_len_mismatch", container([raw_mismatch]), "BAD_LENGTH"),
            ("bomb_ratio", container([bomb], flags=1), "BOMB_LIMIT"),
            ("frame_header_truncated", trunc_fh, "TRUNCATED"),
            ("frame_payload_truncated", trunc_pay, "TRUNCATED"),
            ("payload_crc_corrupt", bytes(crc_bad), "BAD_CRC"),
        ]
        for name, data, code in cases:
            with self.subTest(name=name):
                self.assert_reject_code(data, code, name)

    # ---- C. LZ77 bitstream ----------------------------------------------
    def test_03_lz_rejects(self):
        def lz_frame(comp, ulen, fcrc=0, flags=1, clen=None):
            return make_frame(b"", codec=1, flags=flags, comp=comp,
                              ulen=ulen, clen=clen if clen is not None else len(comp),
                              fcrc=fcrc)
        cases = [
            # ctrl byte present but a literal flag has no byte
            ("lz_missing_literal", lz_frame(b"\x00", 5), "BAD_LZ"),
            # one literal then control group ends / input ends
            ("lz_truncated_literal", lz_frame(b"\x00A", 5), "BAD_LZ"),
            # match flag at bit0 with only one token byte
            ("lz_truncated_token", lz_frame(b"\x01\x20", 10), "BAD_LZ"),
            # dist=5 with op=0 -> back reference before output start
            ("lz_backref_oob", lz_frame(bytes([0x01, 0x40, 0x00]), 10), "BAD_LZ"),
            # literal A then match len 18 exceeding remaining ulen (4-1)
            ("lz_match_overrun", lz_frame(bytes([0x02, 0x41, 0x0F, 0x00]), 4), "BAD_LZ"),
            # valid abcabc stream plus one leftover input byte
            ("lz_trailing_byte", lz_frame(LZ_ABCABC + b"\x00", 6,
                                          fcrc=crc32(LZ_ABCABC_BODY)), "BAD_LZ"),
            # literal encoding of i1e plus a leftover byte
            ("lz_trailing_lit", lz_frame(lz_encode_literals(b"i1e") + b"Z", 3,
                                         fcrc=crc32(b"i1e")), "BAD_LZ"),
            # 8 literals fill 8 of ulen 9; second control byte missing
            ("lz_missing_second_ctrl", lz_frame(b"\x00" + b"01234567", 9), "BAD_LZ"),
            # token claims dist 4096 (field max) but op small; ulen=96 keeps
            # the header bomb ratio (96 <= 3*32) from firing first.
            ("lz_dist_too_far", lz_frame(bytes([0x01, 0xFF, 0xFF]), 96), "BAD_LZ"),
            # control byte says match but token fully absent
            ("lz_token_absent", lz_frame(b"\x01", 10), "BAD_LZ"),
        ]
        for name, frame, code in cases:
            with self.subTest(name=name):
                self.assert_reject_code(container([frame], flags=1), code, name)

    def test_04_lz_valid_streams(self):
        body = b"li1e2:hie"  # list + int + string = 3 nodes
        comp = lz_encode_literals(body)
        doc = self.assert_accept(
            container([make_frame(body, codec=1, comp=comp,
                                  ulen=len(body), fcrc=crc32(body))], flags=1),
            nodes=3, name="lz_literals")
        self.assertEqual(doc["total_bytes"], len(body))

        # Greedy matches (including overlapping/RLE-style runs) must round
        # trip byte-for-byte; the frame CRC over the decompressed body proves
        # the copy engine produced exactly the right output.
        rep = b"l10:012345678910:0123456789e"
        comp2 = lz_encode(rep)
        self.assertNotEqual(comp2, lz_encode_literals(rep), "encoder should find matches")
        doc2 = self.assert_accept(
            container([make_frame(rep, codec=1, comp=comp2,
                                  ulen=len(rep), fcrc=crc32(rep))], flags=1),
            nodes=3, name="lz_match")
        self.assertEqual(doc2["total_bytes"], len(rep))

        # A repetitive dict body exercises matches across key/value bytes.
        rep3 = b"d3:abc3:abc3:xyz3:xyze"
        # NOTE: keys must be strictly ascending: "abc" then "xyz" is fine,
        # but "abc" appears as both key and value pairs -- structure below
        # is d(k1=abc -> v=abc)(k2=xyz -> v=xyz)e which is ordered.
        comp3 = lz_encode(rep3)
        doc3 = self.assert_accept(
            container([make_frame(rep3, codec=1, comp=comp3,
                                  ulen=len(rep3), fcrc=crc32(rep3))], flags=1),
            nodes=5, name="lz_match_dict")
        self.assertEqual(doc3["total_bytes"], len(rep3))

    # ---- D. strict integers --------------------------------------------
    def test_05_integer_canonical(self):
        rejects = [
            ("int_empty", b"ie", "BAD_INT"),
            ("int_neg_zero", b"i-0e", "BAD_INT"),
            ("int_plus", b"i+1e", "BAD_INT"),
            ("int_leading_zero", b"i01e", "BAD_INT"),
            ("int_neg_leading_zero", b"i-01e", "BAD_INT"),
            ("int_double_zero", b"i00e", "BAD_INT"),
            ("int_overflow_pos", b"i9223372036854775808e", "BAD_INT"),
            ("int_overflow_neg", b"i-9223372036854775809e", "BAD_INT"),
            ("int_huge", b"i" + b"9" * 40 + b"e", "BAD_INT"),
            ("int_non_decimal", b"i12ae", "BAD_INT"),
            ("int_space", b"i1 2e", "BAD_INT"),
            ("int_trailing_junk", b"i1e2", "TRAILING_VALUE"),
        ]
        for name, body, code in rejects:
            with self.subTest(name=name):
                self.assert_reject_code(container([make_frame(body)]), code, name)
        for name, body in [
            ("int_zero", b"i0e"),
            ("int_max", b"i9223372036854775807e"),
            ("int_min", b"i-9223372036854775808e"),
            ("int_normal", b"i-123456789012345e"),
        ]:
            with self.subTest(name=name):
                doc = self.assert_accept(container([make_frame(body)]), nodes=1, name=name)
                self.assertEqual(doc["total_bytes"], len(body))

    # ---- E. strict byte strings -----------------------------------------
    def test_06_bytestring_canonical(self):
        rejects = [
            ("str_leading_zero", b"01:a", "BAD_STR"),
            ("str_leading_zero_2", b"00:abc", "BAD_STR"),
            ("str_sign_prefix_plus", b"+3:abc", "BAD_SYNTAX"),
            ("str_sign_prefix_minus", b"-3:abc", "BAD_SYNTAX"),
            ("str_sign_after_digits", b"1+3:a", "BAD_STR"),
            ("str_no_colon", b"3abc", "BAD_STR"),
            ("str_colon_eof", b"3:", "TRUNCATED"),
            ("str_len_oob", b"5:ab", "TRUNCATED"),
            ("str_len_huge", b"999999999999999999999:abc", "TRUNCATED"),
            ("str_empty_len_bad", b"00:", "BAD_STR"),
        ]
        for name, body, code in rejects:
            with self.subTest(name=name):
                self.assert_reject_code(container([make_frame(body)]), code, name)
        for name, body, nodes in [
            ("str_empty", b"0:", 1),
            ("str_simple", b"3:abc", 1),
            ("str_zero_length_digit", b"1:0", 1),  # length-1 string containing "0"
            ("str_binary", b"4:\x00\x01\x02\xff", 1),
            ("str_long", b"5:" + b"X" * 5, 1),
        ]:
            with self.subTest(name=name):
                self.assert_accept(container([make_frame(body)]), nodes=nodes, name=name)

    # ---- F. dictionaries: keys, UTF-8, order ----------------------------
    def test_07_dict_keys_and_order(self):
        rejects = [
            # key is an integer / list / dict / bare letter
            ("key_int", b"di1e2:ae", "BAD_DICT_KEY"),
            ("key_list", b"dl1e2:ae", "BAD_DICT_KEY"),
            ("key_dict", b"dd1:ae", "BAD_DICT_KEY"),
            ("key_letter", b"dx1:ae", "BAD_DICT_KEY"),
            # invalid UTF-8 keys
            ("key_bad_continuation", b"d1:\xff1:ax", "BAD_UTF8"),
            ("key_truncated_utf8", b"d2:\xc3a1:ax", "BAD_UTF8"),
            ("key_overlong", b"d2:\xc0\x801:ax", "BAD_UTF8"),
            ("key_surrogate", b"d3:\xed\xa0\x801:ax", "BAD_UTF8"),
            ("key_too_high", b"d4:\xf4\x90\x80\x801:ax", "BAD_UTF8"),
            ("key_nul", b"d2:a\x001:ax", "BAD_UTF8"),
            # ordering
            ("keys_reversed", b"d3:bbb1:x3:aaa1:ye", "BAD_DICT_ORDER"),
            ("keys_duplicate", b"d1:a1:x1:a1:ye", "BAD_DICT_ORDER"),
            ("keys_prefix_reverse", b"d2:ab1:x1:a1:ye", "BAD_DICT_ORDER"),
            # missing value after key -> 'e' used as value prefix
            ("dict_missing_value", b"d1:ae", "BAD_SYNTAX"),
            # unclosed dict / list
            ("dict_unclosed", b"d1:a1:x", "TRUNCATED"),
            ("list_unclosed", b"li1e", "TRUNCATED"),
            ("list_unclosed_empty", b"l", "TRUNCATED"),
            ("dict_unclosed_empty", b"d", "TRUNCATED"),        ]
        for name, body, code in rejects:
            with self.subTest(name=name):
                self.assert_reject_code(container([make_frame(body)]), code, name)

        # valid UTF-8 keys (multibyte) in ascending byte order
        # "é" = C3 A9 (2 bytes) ; "€" = E2 82 AC (3 bytes) ; C3 < E2
        body = b"d2:\xc3\xa91:x3:\xe2\x82\xac1:ye"
        doc = self.assert_accept(container([make_frame(body)]),
                                 nodes=5, name="utf8_keys")  # dict + 2 keys + 2 vals
        self.assertEqual(doc["frames"], 1)

        # empty key sorts first
        body = b"d0:1:x1:a1:ye"
        self.assert_accept(container([make_frame(body)]), nodes=5, name="empty_key")

    # ---- G. depth and node limits --------------------------------------
    def test_08_depth_limit(self):
        for depth, code in [(64, None), (65, "DEPTH_LIMIT"), (100, "DEPTH_LIMIT"),
                            (500, "DEPTH_LIMIT"), (100000, "DEPTH_LIMIT")]:
            body = b"l" * depth + b"i0e" + b"e" * depth
            data = container([make_frame(body)])
            if code is None:
                with self.subTest(depth=depth):
                    doc = self.assert_accept(data, nodes=depth + 1, name=f"depth_{depth}")
                    self.assertEqual(doc["nodes"], depth + 1)
            else:
                with self.subTest(depth=depth):
                    self.assert_reject_code(data, code, f"depth_{depth}")

        # Properly nested DICT chain: each level is d1:k<inner>e (the nested
        # dict is a VALUE, so a key precedes it). Depth 64 accepted, 65 rejected.
        inner_dict = b"d1:a1:be"  # one dict (depth 1), key a -> value b
        chain64 = inner_dict
        for _ in range(63):       # wrap 63 times -> total container depth 64
            chain64 = b"d1:k" + chain64 + b"e"
        with self.subTest(name="dict_depth_64"):
            self.assert_accept(container([make_frame(chain64)]), name="dict_depth_64")
        chain65 = b"d1:k" + chain64 + b"e"  # depth 65 -> DEPTH_LIMIT
        self.assert_reject_code(container([make_frame(chain65)]),
                                "DEPTH_LIMIT", "dict_depth_65")

    def test_09_node_limit(self):
        # max_nodes=3: list + int + string = 3 nodes exactly -> ok
        body = b"li1e2:hie"
        self.assert_accept(container([make_frame(body)], max_nodes=3),
                           nodes=3, name="nodes_at_limit")
        # one more node -> NODE_LIMIT (the list is still open when the
        # fourth child is dispatched, so the cap fires first)
        body2 = b"li1e2:hii2e"
        self.assert_reject_code(container([make_frame(body2)], max_nodes=3),
                                "NODE_LIMIT", "nodes_over_limit")
        # max_nodes=1 with a single int
        self.assert_accept(container([make_frame(b"i0e")], max_nodes=1),
                           nodes=1, name="nodes_one")
        # list wraps one int: 2 nodes > 1
        self.assert_reject_code(container([make_frame(b"li0e")], max_nodes=1),
                                "NODE_LIMIT", "nodes_list_over")
        # huge child count against small cap inside one list; the cap must
        # stop parsing promptly instead of scanning/allocating everything.
        body = b"l" + b"".join(b"i0e" for _ in range(5000)) + b"e"
        self.assert_reject_code(container([make_frame(body)], max_nodes=100),
                                "NODE_LIMIT", "nodes_bomb")

    # ---- H. trailing value ----------------------------------------------
    def test_10_trailing_value(self):
        cases = [
            ("two_ints", b"i1ei2e", "TRAILING_VALUE"),
            ("value_then_e", b"i1ee", "TRAILING_VALUE"),
            ("dict_then_garbage", GOOD_BODY + b"x", "TRAILING_VALUE"),
            ("list_then_int", b"le" + b"i1e", "TRAILING_VALUE"),
        ]
        for name, body, code in cases:
            with self.subTest(name=name):
                self.assert_reject_code(container([make_frame(body)]), code, name)

    # ---- I. multi-frame, mixed codecs, digest continuity ----------------
    def test_11_multi_frame(self):
        b1 = GOOD_BODY                                   # 5 nodes raw
        b2 = b"li1e2:hie"                                # 3 nodes raw
        lz_body = b"d1:a1:b1:c1:de"                      # dict + 2 keys + 2 vals = 5
        lz_comp = lz_encode(lz_body)
        f1 = make_frame(b1)
        f2 = make_frame(b2)
        f3 = make_frame(lz_body, codec=1, comp=lz_comp,
                        ulen=len(lz_body), fcrc=crc32(lz_body))
        data = make_header(3, flags=1) + f1 + f2 + f3
        doc = self.assert_accept(data, frames=3, nodes=5 + 3 + 5, name="multi_mixed")
        # expected FNV-1a over concatenated decompressed payloads
        h = 14695981039346656037
        for payload in (b1, b2, lz_body):
            for ch in payload:
                h ^= ch
                h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        self.assertEqual(doc["digest"], f"{h:016x}")
        self.assertEqual(doc["total_bytes"], len(b1) + len(b2) + len(lz_body))

    def test_12_deep_valid_nested_accuracy(self):
        # 60 outer lists around one dict with 1-byte key/value; max depth 61.
        body = b"l" * 60 + b"d1:k1:ve" + b"e" * 60
        # 60 list nodes + 1 dict + 1 key string + 1 value string = 63
        nodes = 63
        doc = self.assert_accept(container([make_frame(body)]), nodes=nodes,
                                 name="deep_nested_61")
        self.assertEqual(doc["total_bytes"], len(body))

    # ---- J. randomized mutation fuzz under the sanitizer binary ----------
    def test_13_fuzz_no_crash(self):
        rng = random.Random(20261209)
        seeds = [GOOD_CONTAINER, container([make_frame(b"li1e2:hie")]),
                 container([make_frame(lz_encode(GOOD_BODY), codec=1,
                                      comp=lz_encode(GOOD_BODY),
                                      ulen=len(GOOD_BODY), fcrc=crc32(GOOD_BODY))],
                          flags=1)]
        targets = [BIN] + ([ASAN_BIN] if ASAN_BIN.exists() else [])
        for it in range(160):
            base = rng.choice(seeds)
            data = bytearray(base)
            for _ in range(rng.randint(1, 4)):
                op = rng.randrange(4)
                if op == 0 and data:  # flip byte
                    data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
                elif op == 1 and data:  # truncate
                    del data[rng.randrange(len(data)):]
                elif op == 2:  # insert random byte
                    data.insert(rng.randrange(len(data) + 1), rng.randrange(256))
                elif data:  # overwrite
                    data[rng.randrange(len(data))] = rng.randrange(256)
            binary = rng.choice(targets)
            env = ASAN_ENV if binary == ASAN_BIN else None
            r = self.run_decode(bytes(data), f"fuzz_{it}.bcz", env=env)
            self.assertNotIn("Sanitizer", r.stderr,
                             f"fuzz {it} ASAN crash: {r.stderr[:1000]}")
            self.assertNotIn("runtime error:", r.stderr,
                             f"fuzz {it} UBSan: {r.stderr[:1000]}")
            if r.returncode not in (0, 1):
                self.fail(f"fuzz {it} signal/rc={r.returncode} stderr={r.stderr[:1000]}")
            if r.returncode == 1:
                doc = json.loads(r.stdout)
                self.assertFalse(doc["ok"])
                self.assertIn(doc["error"], {
                    "BAD_MAGIC", "BAD_VERSION", "BAD_FLAGS", "BAD_HEADER", "BAD_CRC",
                    "TRUNCATED", "TRAILING_DATA", "BAD_FRAME_MAGIC", "BAD_CODEC",
                    "BAD_FRAME_HEADER", "BAD_LENGTH", "BOMB_LIMIT", "BAD_LZ",
                    "BAD_INT", "BAD_STR", "BAD_DICT_KEY", "BAD_UTF8",
                    "BAD_DICT_ORDER", "DEPTH_LIMIT", "NODE_LIMIT",
                    "TRAILING_VALUE", "BAD_SYNTAX", "IO_ERROR"})


class TestAsanCatalog(TestReleaseCatalog):
    """Run the identical catalog against the ASan+UBSan build."""
    binary = ASAN_BIN if ASAN_BIN.exists() else BIN
    label = "asan"

    def run_decode(self, data, name="case.bcz", env=None):
        if self.binary == ASAN_BIN:
            env = ASAN_ENV
        return super().run_decode(data, name, env=env)


if __name__ == "__main__":
    unittest.main(verbosity=2)
