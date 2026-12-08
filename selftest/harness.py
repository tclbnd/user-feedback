#!/usr/bin/env python3
"""
Self-verification harness for the hardened zarpack (ZAR5) decoder.

Builds ~90 malformed/valid archives per the README spec, runs both the
release binary (./zarpack) and the ASan+UBSan binary (./zarpack_asan),
checks the exact spec error code / success JSON (including the FNV digest
oracle), and scans diagnostic builds for sanitizer reports.

Modes:
  python3 selftest/harness.py          run all cases
  python3 selftest/harness.py fuzz    mutation fuzzing under ASan
  python3 selftest/harness.py perf    throughput / RSS gate check
"""

import json
import os
import random
import resource
import struct
import subprocess
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CASEDIR = HERE / "cases"
CASEDIR.mkdir(parents=True, exist_ok=True)
REL_BIN = str(ROOT / "zarpack")
ASAN_BIN = str(ROOT / "zarpack_asan")

FNV_OFFSET = 14695981039346656037
FNV_PRIME = 1099511628211
MASK64 = (1 << 64) - 1

MAX_TOTAL = 67108864
ZAR_MAGIC = b"ZAR5"
ZENT_MAGIC = b"ZENT"


# ----------------------------------------------------------------------
# FNV-1a oracle (must match src/zarpack.c exactly)
# ----------------------------------------------------------------------

def fnv_upd(h, data):
    for b in data:
        h ^= b
        h = (h * FNV_PRIME) & MASK64
    return h


def oracle_digest(specs):
    h = FNV_OFFSET
    nfiles = 0
    nlinks = 0
    total = 0
    for s in specs:
        kind = s["kind"]
        mode = s.get("mode", 0o644)
        path = s["path"]
        target = s.get("target", b"")
        if isinstance(path, str):
            path = path.encode()
        if isinstance(target, str):
            target = target.encode()
        ulen = s.get("ulen")
        if ulen is None:
            ulen = len(s.get("data", b"")) if kind == 1 else 0
        rec = struct.pack("<BHHHI", kind, mode, len(path), len(target), ulen)
        h = fnv_upd(h, rec)
        h = fnv_upd(h, path)
        h = fnv_upd(h, target)
        data = s.get("data", b"") if kind == 1 else b""
        if isinstance(data, str):
            data = data.encode()
        h = fnv_upd(h, data)
        if kind == 1:
            nfiles += 1
            total += ulen
        elif kind in (3, 4):
            nlinks += 1
    return {"entries": len(specs), "files": nfiles, "links": nlinks,
            "total_bytes": total, "digest": "%016x" % h}


# ----------------------------------------------------------------------
# ZAR5 builders
# ----------------------------------------------------------------------

def build_header(flags=0, count=1, max_total=MAX_TOTAL, max_depth=8,
                 version=5, magic=b"ZAR5", reserved=0, crc="auto"):
    body = struct.pack("<4sHHIIIQ", magic, version, flags, count,
                       max_total, max_depth, reserved)
    if crc == "auto":
        c = zlib.crc32(body) & 0xFFFFFFFF
    elif crc is None:
        c = 0
    else:
        c = crc
    return body + struct.pack("<I", c)


def build_entry_header(kind=1, codec=0, mode=0o644, plen=0, tlen=0,
                       clen=0, ulen=0, mtime=1700000000, pcrc=0,
                       magic=b"ZENT"):
    return struct.pack("<4sBBHHHIIQI", magic, kind, codec, mode, plen,
                       tlen, clen, ulen, mtime, pcrc)


def lz77_encode(data):
    """Flag-group LZ77 encoder matching the README bitstream format:
    each group starts with a ctrl byte; bit b (LSB first) = 0 -> literal
    byte, = 1 -> LE u16 token with dist=(tok>>4)+1, len=(tok&15)+3."""
    out = bytearray()
    n = len(data)
    i = 0
    # position index for 3-byte keys
    table = {}
    while i < n:
        ctrl_pos = len(out)
        out.append(0)
        flags = 0
        for bit in range(8):
            if i >= n:
                break
            best_len = 0
            best_dist = 0
            if i + 3 <= n:
                key = bytes(data[i:i + 3])
                cand = table.get(key, [])
                for j in reversed(cand[-32:]):
                    d = i - j
                    if d <= 0 or d > 4096:
                        continue
                    L = 0
                    maxL = min(18, n - i)
                    while L < maxL and data[i + L] == data[j + (L % d)]:
                        L += 1
                    if L > best_len:
                        best_len = L
                        best_dist = d
                        if L >= 18:
                            break
            if best_len >= 3:
                tok = ((best_dist - 1) << 4) | (best_len - 3)
                out += struct.pack("<H", tok)
                flags |= 1 << bit
                for k in range(best_len):
                    key = bytes(data[i + k:i + k + 3])
                    table.setdefault(key, []).append(i + k)
                i += best_len
            else:
                out.append(data[i])
                if i + 3 <= n:
                    table.setdefault(bytes(data[i:i + 3]), []).append(i)
                i += 1
        out[ctrl_pos] = flags
    return bytes(out)


def mkentry(path=b"a.txt", kind=1, codec=None, mode=0o644, target=b"",
            data=b"", compress=False, mtime=1700000000, pcrc=None,
            magic=b"ZENT", plen=None, tlen=None, clen=None, ulen=None,
            payload=None):
    if isinstance(path, str):
        path = path.encode("utf-8")
    if isinstance(target, str):
        target = target.encode("utf-8")
    if codec is None:
        codec = 1 if (kind == 1 and compress) else 0

    if payload is not None:
        body = payload
        if clen is None:
            clen = len(body)
        if ulen is None:
            ulen = len(body) if kind == 1 else 0
        if pcrc is None and kind == 1:
            pcrc = zlib.crc32(data if data else body) & 0xFFFFFFFF
        elif pcrc is None:
            pcrc = 0
    elif kind == 1 and codec == 1:
        body = lz77_encode(data)
        if clen is None:
            clen = len(body)
        if ulen is None:
            ulen = len(data)
        if pcrc is None:
            pcrc = zlib.crc32(data) & 0xFFFFFFFF
    elif kind == 1:
        body = data
        if clen is None:
            clen = len(data)
        if ulen is None:
            ulen = len(data)
        if pcrc is None:
            pcrc = zlib.crc32(data) & 0xFFFFFFFF
    else:
        body = b""
        if clen is None:
            clen = 0
        if ulen is None:
            ulen = 0
        if pcrc is None:
            pcrc = 0

    if pcrc == "bad":
        pcrc = (zlib.crc32(data if kind == 1 else b"") & 0xFFFFFFFF) ^ 0xDEADBEEF
    if plen is None:
        plen = len(path)
    if tlen is None:
        tlen = len(target)

    h = build_entry_header(kind=kind, codec=codec, mode=mode, plen=plen,
                           tlen=tlen, clen=clen if clen is not None else 0,
                           ulen=ulen if ulen is not None else 0,
                           mtime=mtime, pcrc=pcrc if pcrc is not None else 0,
                           magic=magic)
    return h + path + target + body


def build_archive(specs, hdrkw=None, raw_header=None):
    hdrkw = dict(hdrkw or {})
    hdrkw.setdefault("count", len(specs))
    blob = raw_header if raw_header is not None else build_header(**hdrkw)
    for s in specs:
        blob += mkentry(**s)
    return blob, oracle_digest(specs)


def flip_byte(blob, off, xor=0xFF):
    b = bytearray(blob)
    b[off] ^= xor
    return bytes(b)


def cut(blob, n):
    return blob[:n]


# ----------------------------------------------------------------------
# Case list: (name, blob, expected_code or None for success, summary)
# ----------------------------------------------------------------------

CASES = []


def case(name, blob, code=None, summary=None):
    # Convenience: a bare entry record is wrapped in a valid file header.
    if blob[:4] == ZENT_MAGIC:
        blob = build_header(count=1) + blob
    CASES.append((name, blob, code, summary))


def valid_multitype_specs():
    return [
        dict(path=b"docs/readme.txt", kind=1, codec=0, mode=0o644,
             data=b"hello zarpack archive"),
        dict(path=b"docs/empty.bin", kind=1, codec=0, mode=0o600, data=b""),
        dict(path=b"bin/compressed.bin", kind=1, codec=1, mode=0o755,
             data=(b"LZ77 flag-group stream! " * 24) + bytes(range(256)) * 4),
        dict(path=b"dir1", kind=2, mode=0o755),
        dict(path=b"dir1/sub", kind=2, mode=0o755),
        dict(path=b"link_to_readme", kind=3, target=b"docs/readme.txt"),
        dict(path=b"dir1/rel_link", kind=3, target=b"../docs/readme.txt"),
        dict(path=b"hard_readme", kind=4, target=b"docs/readme.txt"),
        dict(path=b"chain_a", kind=3, target=b"chain_b"),
        dict(path=b"chain_b", kind=3, target=b"docs/readme.txt"),
        dict(path=b"dangling", kind=3, target=b"does/not/exist"),
        dict(path=b"rle.bin", kind=1, codec=1, mode=0o644,
             data=b"AAAAAAAAAAAAAAAA" + b"ABCABCABCABC" * 30 + b"\x00\x01\x02" * 40),
    ]


def register_cases():
    # ---- valid archives (oracle compared) ----
    blob, summ = build_archive(valid_multitype_specs(),
                               hdrkw=dict(flags=1, max_depth=8))
    case("valid_multitype_lz_links", blob, None, summ)

    blob, summ = build_archive([
        dict(path=b"a.txt", kind=1, data=b"hello zarpack archive", mode=0o644),
    ], hdrkw=dict(count=1, max_total=1024 * 1024, max_depth=4))
    case("valid_basic_smoke", blob, None, summ)

    blob, summ = build_archive([
        dict(path=b"f%03d.bin" % i, kind=1, data=bytes((i * 31 + j) & 0xFF for j in range(4096)))
        for i in range(24)
    ], hdrkw=dict(flags=0, max_total=64 * 1024 * 1024))
    case("valid_24_members_raw", blob, None, summ)

    blob, summ = build_archive([
        dict(path=b"onlyraw", kind=1, codec=0, data=b"x" * 1000),
        dict(path=b"flagson_raw_only", kind=1, codec=0, data=b"y" * 10),
    ], hdrkw=dict(flags=1))
    case("valid_flags1_raw_only", blob, None, summ)

    case("valid_mode_777",
         build_archive([dict(path=b"m", kind=1, mode=0o777, data=b"m")],
                       hdrkw=dict(count=1))[0],
         None, build_archive([dict(path=b"m", kind=1, mode=0o777, data=b"m")])[1])

    long_path = b"a" * 256
    blob, summ = build_archive([dict(path=long_path, kind=1, data=b"long")],
                               hdrkw=dict(count=1))
    case("valid_path_len_256", blob, None, summ)

    # dirs added after children (implicit/explicit)
    specs = [
        dict(path=b"a/b/c.txt", kind=1, data=b"deep"),
        dict(path=b"a/b", kind=2),
        dict(path=b"a", kind=2),
    ]
    blob, summ = build_archive(specs)
    case("valid_dirs_after_children", blob, None, summ)

    # safe relative symlink resolving inside root
    specs = [
        dict(path=b"target/file", kind=1, data=b"ok"),
        dict(path=b"links/up", kind=3, target=b"../target/file"),
    ]
    blob, summ = build_archive(specs)
    case("valid_relative_symlink", blob, None, summ)

    # chain exactly at depth limit (max_depth=3, 3 symlinks -> file)
    specs = [
        dict(path=b"f", kind=1, data=b"f"),
        dict(path=b"c0", kind=3, target=b"c1"),
        dict(path=b"c1", kind=3, target=b"c2"),
        dict(path=b"c2", kind=3, target=b"f"),
    ]
    blob, summ = build_archive(specs, hdrkw=dict(max_depth=3))
    case("valid_chain_at_depth_limit", blob, None, summ)

    # 4096 entries stress
    specs = [dict(path=b"e/%04d" % i, kind=1, data=bytes([i & 0xFF]))
             for i in range(4096)]
    blob, summ = build_archive(specs, hdrkw=dict(count=4096))
    case("valid_4096_entries", blob, None, summ)

    # ---- file header / truncation ----
    good = build_header(count=1) + mkentry(path=b"a", data=b"x")
    case("hdr_file_0_bytes", b"", "TRUNCATED")
    case("hdr_file_10_bytes", b"ZAR5" + b"\x00" * 6, "TRUNCATED")
    case("hdr_file_31_bytes", build_header(count=1)[:31], "TRUNCATED")
    case("hdr_exact32_no_entries", build_header(count=1), "TRUNCATED")
    case("bad_magic", b"NOPE" + b"\x00" * 32, "BAD_MAGIC")
    case("bad_magic_zarp", build_header(magic=b"ZARP"), "BAD_MAGIC")
    case("bad_version_4", build_header(version=4), "BAD_VERSION")
    case("bad_version_6", build_header(version=6), "BAD_VERSION")
    case("bad_flags_bit1", build_header(flags=2), "BAD_FLAGS")
    case("bad_flags_high", build_header(flags=0xFFFF), "BAD_FLAGS")
    case("bad_count_zero", build_header(count=0), "BAD_HEADER")
    case("bad_count_4097", build_header(count=4097), "BAD_HEADER")
    case("bad_maxtotal_zero", build_header(max_total=0), "BAD_HEADER")
    case("bad_maxtotal_over", build_header(max_total=MAX_TOTAL + 1), "BAD_HEADER")
    case("bad_maxdepth_zero", build_header(max_depth=0), "BAD_HEADER")
    case("bad_maxdepth_17", build_header(max_depth=17), "BAD_HEADER")
    case("bad_reserved", build_header(reserved=1), "BAD_HEADER")
    hbc = bytearray(build_header())
    hbc[28] ^= 0xFF  # corrupt hdr_crc field only
    case("bad_header_crc_field", bytes(hbc), "BAD_CRC")
    hbc2 = bytearray(build_header(count=2, max_total=256))
    # max_total=256 -> LE bytes [00,01,00,00] at offsets 12..15; flipping
    # offset 12 yields 257, still inside [1,64MiB], so only the CRC is bad.
    hbc2[12] ^= 0x01
    case("bad_header_crc_data_byte", bytes(hbc2), "BAD_CRC")

    case("trailing_garbage_byte", good + b"J", "TRAILING_DATA")
    case("trailing_garbage_block", good + b"\x00\x01\x02tail", "TRAILING_DATA")
    case("trunc_entry_header_10",
         build_header(count=1) + eh_entry_partial(10), "TRUNCATED")
    case("trunc_entry_header_31",
         build_header(count=1) + b"ZENT" + b"\x00" * 27, "TRUNCATED")
    case("trunc_path_bytes",
         build_header(count=1) + build_entry_header(plen=10) + b"short",
         "TRUNCATED")
    case("trunc_target_bytes",
         build_header(count=1) + build_entry_header(kind=3, tlen=10, plen=1)
         + b"l" + b"ab", "TRUNCATED")
    case("trunc_payload_raw",
         build_header(count=1)
         + build_entry_header(kind=1, codec=0, plen=1, clen=10, ulen=10, pcrc=1)
         + b"a" + b"1234", "TRUNCATED")

    # ---- entry header fields ----
    case("bad_entry_magic",
         build_header(count=1) + mkentry(magic=b"XXXX", path=b"a", data=b"x"),
         "BAD_ENTRY_MAGIC")
    case("bad_kind_0", mkentry(kind=0, path=b"a"), "BAD_KIND")
    case("bad_kind_5", mkentry(kind=5, path=b"a"), "BAD_KIND")
    case("bad_codec_2", mkentry(codec=2, path=b"a", data=b"x"), "BAD_CODEC")
    case("codec1_with_flags0",
         build_archive([dict(path=b"a", kind=1, compress=True, data=b"hello")],
                       hdrkw=dict(flags=0))[0], "BAD_CODEC")
    case("codec1_kind_dir",
         mkentry(kind=2, codec=1, path=b"d"), "BAD_CODEC")
    case("mode_setuid", mkentry(mode=0o4000, path=b"a", data=b"x"), "BAD_MODE")
    case("mode_setgid", mkentry(mode=0o2000, path=b"a", data=b"x"), "BAD_MODE")
    case("mode_sticky", mkentry(mode=0o1000, path=b"a", data=b"x"), "BAD_MODE")
    case("mode_highbits", mkentry(mode=0xFFFF, path=b"a", data=b"x"), "BAD_MODE")
    case("mode_0o1000_dec512", mkentry(mode=512, path=b"a", data=b"x"), "BAD_MODE")
    case("path_len_0",
         build_header(count=1) + build_entry_header(kind=2, plen=0), "BAD_PATH")
    case("path_len_257",
         build_header(count=1) + build_entry_header(kind=2, plen=257)
         + b"a" * 257, "BAD_PATH")
    case("tlen_nonzero_file",
         mkentry(kind=1, path=b"a", target=b"z", data=b"d"), "BAD_LINK")
    case("tlen_nonzero_dir",
         mkentry(kind=2, path=b"d", target=b"z"), "BAD_LINK")
    case("tlen_zero_symlink",
         mkentry(kind=3, path=b"l", target=b""), "BAD_LINK")
    case("tlen_zero_hardlink",
         mkentry(kind=4, path=b"h", target=b""), "BAD_LINK")
    case("tlen_257_symlink",
         build_header(count=1)
         + build_entry_header(kind=3, plen=1, tlen=257) + b"l" + b"t" * 257,
         "BAD_LINK")
    case("dir_clen_nonzero",
         build_header(count=1) + build_entry_header(kind=2, plen=1, clen=5)
         + b"d", "BAD_LENGTH")
    case("symlink_ulen_nonzero",
         build_header(count=1)
         + build_entry_header(kind=3, plen=1, tlen=1, ulen=3) + b"l" + b"t",
         "BAD_LENGTH")
    case("hardlink_clen_ulen_nonzero",
         build_header(count=1)
         + build_entry_header(kind=4, plen=1, tlen=1, clen=2, ulen=2)
         + b"h" + b"t", "BAD_LENGTH")
    case("member_clen_over_1m",
         build_header(count=1)
         + build_entry_header(kind=1, codec=0, plen=1, clen=1048577,
                              ulen=1048577, pcrc=0) + b"a", "BAD_LENGTH")
    case("member_ulen_over_1m",
         build_header(count=1)
         + build_entry_header(kind=1, codec=0, plen=1, clen=10,
                              ulen=1048577, pcrc=0) + b"a" + b"x" * 10,
         "BAD_LENGTH")
    case("raw_clen_ulen_mismatch",
         mkentry(path=b"a", data=b"abc", clen=99, ulen=3), "BAD_LENGTH")
    case("lz_zero_lengths",
         build_header(count=1, flags=1)
         + build_entry_header(kind=1, codec=1, plen=1, clen=0, ulen=5) + b"a",
         "BAD_LENGTH")
    case("bomb_ratio_4000_100",
         build_header(count=1, flags=1)
         + build_entry_header(kind=1, codec=1, plen=4, clen=100, ulen=4000,
                              pcrc=0) + b"bomb" + b"\x00" * 100,
         "BOMB_LIMIT")
    case("bomb_ratio_extreme",
         build_header(count=1, flags=1)
         + build_entry_header(kind=1, codec=1, plen=1, clen=1,
                              ulen=1048576, pcrc=0) + b"b" + b"\x00",
         "BOMB_LIMIT")
    bomb_specs = [dict(path=b"f0", kind=1, data=b"x" * 60),
                   dict(path=b"f1", kind=1, data=b"y" * 60)]
    case("bomb_cumulative_total",
         build_archive(bomb_specs, hdrkw=dict(count=2, max_total=100))[0],
         "BOMB_LIMIT")
    case("bad_mtime", mkentry(path=b"a", data=b"x", mtime=4102444801),
         "BAD_MTIME")
    case("nonfile_pcrc_nonzero",
         build_header(count=1) + build_entry_header(kind=2, plen=1, pcrc=12345)
         + b"d", "BAD_CRC")
    case("payload_crc_wrong_field",
         mkentry(path=b"a", data=b"hello", pcrc=0x12345678), "BAD_CRC")
    good_raw = mkentry(path=b"a", data=b"hello")
    # full archive: header32 + eh32 + path1 = 65 -> payload 'hello' starts at 65
    full_raw = build_header(count=1) + good_raw
    case("payload_crc_corrupt_byte", flip_byte(full_raw, 65), "BAD_CRC")
    case("header_crc_vs_payload_independent",
         flip_byte(build_archive([dict(path=b"a", kind=1, data=b"hello")])[0],
                   30), "BAD_CRC")

    # ---- path lexical / UTF-8 ----
    case("path_invalid_utf8", mkentry(path=b"a\xffb", kind=2), "BAD_UTF8")
    case("path_embedded_nul", mkentry(path=b"a\x00b", kind=2), "BAD_UTF8")
    case("target_invalid_utf8",
         mkentry(kind=3, path=b"l", target=b"a\xffb"), "BAD_UTF8")
    case("target_embedded_nul",
         mkentry(kind=3, path=b"l", target=b"a\x00b"), "BAD_UTF8")
    case("path_leading_slash", mkentry(path=b"/etc/passwd", kind=2),
         "PATH_TRAVERSAL")
    case("path_backslash", mkentry(path=b"a\\b", kind=2), "PATH_TRAVERSAL")
    case("path_double_slash", mkentry(path=b"a//b", kind=2),
         "PATH_TRAVERSAL")
    case("path_trailing_slash", mkentry(path=b"a/", kind=2),
         "PATH_TRAVERSAL")
    case("path_dot_segment", mkentry(path=b"a/./b", kind=2),
         "PATH_TRAVERSAL")
    case("path_dotdot_segment", mkentry(path=b"a/../b", kind=2),
         "PATH_TRAVERSAL")
    case("path_drive_C", mkentry(path=b"C:foo", kind=2), "PATH_TRAVERSAL")
    case("path_drive_c_lower", mkentry(path=b"c:/x", kind=2),
         "PATH_TRAVERSAL")

    # ---- tree conflicts ----
    case("dup_same_path",
         build_archive([dict(path=b"a.txt", kind=1, data=b"1"),
                        dict(path=b"a.txt", kind=1, data=b"2")])[0],
         "PATH_CONFLICT")
    case("ancestor_file_blocks_child",
         build_archive([dict(path=b"a", kind=1, data=b"f"),
                        dict(path=b"a/b", kind=1, data=b"g")])[0],
         "PATH_CONFLICT")
    case("child_then_file_ancestor",
         build_archive([dict(path=b"a/b", kind=1, data=b"g"),
                        dict(path=b"a", kind=1, data=b"f")])[0],
         "PATH_CONFLICT")
    case("dir_and_file_same_name",
         build_archive([dict(path=b"a", kind=2),
                        dict(path=b"a", kind=1, data=b"x")])[0],
         "PATH_CONFLICT")
    case("symlink_prefix_blocks_child",
         build_archive([dict(path=b"l", kind=3, target=b"x"),
                        dict(path=b"l/y", kind=1, data=b"z")])[0],
         "SYMLINK_ESCAPE")
    case("symlink_prefix_blocks_deep_child",
         build_archive([dict(path=b"d/l", kind=3, target=b"x"),
                        dict(path=b"d/l/sub/f", kind=1, data=b"z")])[0],
         "SYMLINK_ESCAPE")
    case("child_then_symlink_ancestor",
         build_archive([dict(path=b"l/y", kind=1, data=b"z"),
                        dict(path=b"l", kind=3, target=b"x")])[0],
         "PATH_CONFLICT")

    # ---- hardlinks ----
    case("hardlink_missing_target",
         build_archive([dict(path=b"a", kind=1, data=b"x"),
                        dict(path=b"h", kind=4, target=b"nope")])[0],
         "BAD_LINK")
    case("hardlink_to_dir",
         build_archive([dict(path=b"d", kind=2),
                        dict(path=b"h", kind=4, target=b"d")])[0],
         "BAD_LINK")
    case("hardlink_to_symlink",
         build_archive([dict(path=b"a", kind=1, data=b"x"),
                        dict(path=b"l", kind=3, target=b"a"),
                        dict(path=b"h", kind=4, target=b"l")])[0],
         "BAD_LINK")
    case("hardlink_to_hardlink",
         build_archive([dict(path=b"a", kind=1, data=b"x"),
                        dict(path=b"h1", kind=4, target=b"a"),
                        dict(path=b"h2", kind=4, target=b"h1")])[0],
         "BAD_LINK")
    case("hardlink_self",
         build_archive([dict(path=b"h", kind=4, target=b"h")])[0],
         "BAD_LINK")
    case("hardlink_forward_ref",
         build_archive([dict(path=b"h", kind=4, target=b"a"),
                        dict(path=b"a", kind=1, data=b"x")])[0],
         "BAD_LINK")
    case("hardlink_target_traversal",
         build_archive([dict(path=b"a", kind=1, data=b"x"),
                        dict(path=b"h", kind=4, target=b"../a")])[0],
         "PATH_TRAVERSAL")
    case("hardlink_target_bad_utf8",
         build_archive([dict(path=b"a", kind=1, data=b"x"),
                        dict(path=b"h", kind=4, target=b"\xff")])[0],
         "BAD_UTF8")

    # ---- symlink escape / loops / depth ----
    case("symlink_abs_target",
         build_archive([dict(path=b"l", kind=3, target=b"/etc/passwd")])[0],
         "PATH_TRAVERSAL")
    case("symlink_backslash_target",
         build_archive([dict(path=b"l", kind=3, target=b"a\\b")])[0],
         "PATH_TRAVERSAL")
    case("symlink_drive_target",
         build_archive([dict(path=b"l", kind=3, target=b"C:/x")])[0],
         "PATH_TRAVERSAL")
    case("symlink_root_dotdot_escape",
         build_archive([dict(path=b"l", kind=3, target=b"../x")])[0],
         "SYMLINK_ESCAPE")
    case("symlink_parent_one_dotdot_escape",
         build_archive([dict(path=b"a/l", kind=3, target=b"../../x")])[0],
         "SYMLINK_ESCAPE")
    case("symlink_deep_dotdot_escape",
         build_archive([dict(path=b"a/b/l", kind=3, target=b"../../../x")])[0],
         "SYMLINK_ESCAPE")
    case("symlink_self_loop",
         build_archive([dict(path=b"l", kind=3, target=b"l")])[0],
         "SYMLINK_LOOP")
    case("symlink_two_cycle",
         build_archive([dict(path=b"a", kind=3, target=b"b"),
                        dict(path=b"b", kind=3, target=b"a")])[0],
         "SYMLINK_LOOP")
    case("symlink_chain_over_depth",
         build_archive([
             dict(path=b"f", kind=1, data=b"f"),
             dict(path=b"c0", kind=3, target=b"c1"),
             dict(path=b"c1", kind=3, target=b"c2"),
             dict(path=b"c2", kind=3, target=b"f"),
         ], hdrkw=dict(max_depth=2))[0], "SYMLINK_LOOP")
    case("symlink_cycle_beyond_depth",
         build_archive([dict(path=b"a", kind=3, target=b"b"),
                        dict(path=b"b", kind=3, target=b"c"),
                        dict(path=b"c", kind=3, target=b"a")],
                       hdrkw=dict(max_depth=16))[0], "SYMLINK_LOOP")

    # ---- LZ bitstream malformed ----
    def lz_blob(comp, ulen, clen=None, path=b"a", flags=1, pcrc=0):
        if clen is None:
            clen = len(comp)
        return (build_header(flags=flags, count=1)
                + build_entry_header(kind=1, codec=1, plen=len(path),
                                     clen=clen, ulen=ulen, pcrc=pcrc)
                + path + comp)

    # match distance 100 with op=0 -> backtrack OOB
    case("lz_dist_oob", lz_blob(b"\x01" + struct.pack("<H", ((100 - 1) << 4)),
                                ulen=4), "BAD_LZ")
    # match length 18 exceeds declared output 2
    case("lz_len_overflow",
         lz_blob(b"\x01" + struct.pack("<H", 0x000F), ulen=2), "BAD_LZ")
    # ctrl says literal but no literal byte
    case("lz_truncated_literal", lz_blob(b"\x00", ulen=8), "BAD_LZ")
    # match token truncated
    case("lz_truncated_token", lz_blob(b"\x01\x30", ulen=8), "BAD_LZ")
    # valid 3 literals then one leftover comp byte
    case("lz_leftover_input", lz_blob(b"\x00abcX", ulen=3), "BAD_LZ")
    # output shorter than declared with stream exhausted
    case("lz_output_short", lz_blob(b"\x00ab", ulen=5), "BAD_LZ")
    # claimed comp byte is absent from the file -> record truncation
    case("lz_payload_missing_byte", lz_blob(b"", ulen=4, clen=1), "TRUNCATED")
    # match dist valid but copy would read... dist==op at op>0 is valid;
    # dist=op+1 style OOB after some literals:
    # ctrl bits: bit0 literal 'A' (op=1); bit1 match token dist=2 (>op=1)
    comp = bytes([0x02]) + b"A" + struct.pack("<H", ((2 - 1) << 4) | 0)
    # ctrl=0b00000010 -> bit0=1? wait bit ordering: bit0 is LSB.
    # We want bit0=0 (literal) and bit1=1 (match): flags = (0<<0)|(1<<1)=0x02
    # body order: literal byte 'A' then token.
    case("lz_dist_oob_after_literal", lz_blob(comp, ulen=6), "BAD_LZ")


def eh_entry_partial(n):
    """First n bytes of a plausible entry header."""
    full = build_entry_header(kind=1, codec=0, plen=1, clen=1, ulen=1, pcrc=1) + b"a" + b"x"
    return full[:n]


# ----------------------------------------------------------------------
# Runner
# ----------------------------------------------------------------------

SANITIZER_MARKERS = ("AddressSanitizer", "UndefinedBehaviorSanitizer",
                     "runtime error:", "ERROR: AddressSanitizer",
                     "SUMMARY: AddressSanitizer", "SUMMARY: UndefinedBehavior")


def run_one(binpath, blob_path, asan=False):
    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=0:symbolize=0"
    env["UBSAN_OPTIONS"] = "halt_on_error=0:print_summary=1"
    try:
        r = subprocess.run([binpath, "decode", str(blob_path)],
                           capture_output=True, timeout=60, env=env)
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return -999, "", "TIMEOUT"


def parse_json(s):
    s = s.strip()
    try:
        return json.loads(s)
    except Exception:
        # find the JSON line
        for line in s.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except Exception:
                    pass
        return None


def run_cases():
    register_cases()
    print("Registered %d cases" % len(CASES))
    failures = []
    n_ok_rel = n_ok_asan = 0
    for idx, (name, blob, code, summary) in enumerate(CASES):
        fpath = CASEDIR / ("case_%03d_%s.zar" % (idx, name.replace("/", "_")))
        fpath.write_bytes(blob)

        rc, out, err = run_one(REL_BIN, fpath)
        j = parse_json(out)
        rel_problem = None
        if code is not None:
            if rc != 1 or j is None or j.get("ok") is not False or j.get("error") != code:
                rel_problem = "release rc=%s json=%s err=%s" % (rc, out.strip()[:200], err.strip()[:200])
            else:
                n_ok_rel += 1
        else:
            if rc != 0 or j is None or not j.get("ok"):
                rel_problem = "release success expected rc0 got rc=%s out=%s err=%s" % (rc, out.strip()[:200], err.strip()[:200])
            else:
                for k in ("entries", "files", "links", "total_bytes", "digest"):
                    if j.get(k) != summary[k]:
                        rel_problem = "digest/summary mismatch %s: got %r want %r (full %s)" % (k, j.get(k), summary[k], j)
                        break
                if rel_problem is None:
                    n_ok_rel += 1

        asan_problem = None
        if os.path.exists(ASAN_BIN):
            rc2, out2, err2 = run_one(ASAN_BIN, fpath, asan=True)
            j2 = parse_json(out2)
            san = [m for m in SANITIZER_MARKERS if m in err2]
            if san:
                asan_problem = "sanitizer report markers=%s stderr=%s" % (san, err2.strip()[:600])
            elif code is not None:
                if rc2 != 1 or j2 is None or j2.get("error") != code:
                    asan_problem = "asan code mismatch rc=%s json=%s stderr=%s" % (rc2, out2.strip()[:200], err2.strip()[:300])
                else:
                    n_ok_asan += 1
            else:
                if rc2 != 0 or j2 is None or not j2.get("ok"):
                    asan_problem = "asan success mismatch rc=%s out=%s stderr=%s" % (rc2, out2.strip()[:200], err2.strip()[:300])
                else:
                    for k in ("entries", "files", "links", "total_bytes", "digest"):
                        if j2.get(k) != summary[k]:
                            asan_problem = "asan summary mismatch %s got %r want %r" % (k, j2.get(k), summary[k])
                            break
                    if asan_problem is None:
                        n_ok_asan += 1

        status = "PASS" if (rel_problem is None and asan_problem is None) else "FAIL"
        if status == "FAIL":
            failures.append((name, rel_problem, asan_problem))
            print("[%s] %s" % (status, name))
            if rel_problem:
                print("    REL: %s" % rel_problem)
            if asan_problem:
                print("    ASAN: %s" % asan_problem)
        else:
            tag = code if code else "OK " + summary["digest"]
            print("[PASS] %-38s %s" % (name, tag))

    print("\n==== case summary: %d total, release-matched %d, asan-matched %d, failures %d ===="
          % (len(CASES), n_ok_rel, n_ok_asan, len(failures)))
    if failures:
        print("FAILED CASES:")
        for name, rp, ap in failures:
            print(" -", name, "|", rp, "|", ap)
        return 1
    return 0


def run_fuzz(rounds=400, seed=20261209):
    rng = random.Random(seed)
    seeds = []
    b, _ = build_archive(valid_multitype_specs(), hdrkw=dict(flags=1))
    seeds.append(b)
    seeds.append(build_header(count=64) + b"".join(
        mkentry(path=b"pkg/file_%03u.bin" % i, data=bytes((j * 31 + 7) & 0xFF for j in range(524288 // 64)))
        for i in range(8)))
    seeds.append(build_archive([
        dict(path=b"l", kind=3, target=b"a/../../x"),
        dict(path=b"a", kind=1, data=b"aaa"),
    ])[0])
    fpath = CASEDIR / "fuzz.zar"
    crashes = 0
    codes = {}
    for r in range(rounds):
        blob = bytearray(rng.choice(seeds))
        for _ in range(rng.randint(1, 6)):
            op = rng.randrange(4)
            if op == 0 and blob:  # flip
                i = rng.randrange(len(blob))
                blob[i] ^= rng.randrange(1, 256)
            elif op == 1 and blob:  # delete
                del blob[rng.randrange(len(blob))]
            elif op == 2:  # insert
                i = rng.randrange(len(blob) + 1)
                blob[i:i] = bytes([rng.randrange(256)])
            elif op == 3 and len(blob) > 4:  # truncate
                del blob[rng.randrange(max(1, len(blob) // 2), len(blob)):]
        fpath.write_bytes(bytes(blob))
        for binpath, label in ((REL_BIN, "rel"), (ASAN_BIN, "asan")):
            rc, out, err = run_one(binpath, fpath, asan=(label == "asan"))
            if rc < 0 or rc not in (0, 1):
                print("CRASH(%s) round %d rc=%s seed=%d len=%d" % (label, r, rc, seed, len(blob)))
                (CASEDIR / ("fuzz_crash_%s_%d.zar" % (label, r))).write_bytes(bytes(blob))
                print(err[:1500])
                crashes += 1
                break
            if label == "asan":
                san = [m for m in SANITIZER_MARKERS if m in err]
                if san:
                    print("SANITIZER(%s) round %d markers=%s" % (label, r, san))
                    (CASEDIR / ("fuzz_san_%d.zar" % r)).write_bytes(bytes(blob))
                    print(err[:2000])
                    crashes += 1
                    break
            j = parse_json(out)
            code = j.get("error") if j and not j.get("ok") else "OK"
            codes[code] = codes.get(code, 0) + 1
        if crashes:
            break
    print("fuzz done rounds=%d crashes=%d" % (rounds, crashes))
    print("code distribution:", json.dumps(codes, sort_keys=True))
    return 1 if crashes else 0


def run_perf():
    rss_before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    best = 0.0
    for _ in range(3):
        r = subprocess.run([REL_BIN, "bench"], capture_output=True, text=True,
                           cwd=str(ROOT))
        if r.returncode != 0:
            print("bench failed:", r.stdout, r.stderr)
            return 1
        j = json.loads(r.stdout.strip())
        best = max(best, j["mb_s"])
        print("bench:", j)
    rss_after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    # macOS/Darwin reports ru_maxrss in bytes; Linux reports KiB.
    rss = max(rss_before, rss_after)
    if sys.platform == "darwin":
        rss_bytes = rss
    else:
        rss_bytes = rss * 1024
    print("best mb_s=%.2f (gate 110); child ru_maxrss=%d (~%.2f MiB, gate 12 MiB)"
          % (best, rss, rss_bytes / 1048576.0))
    ok = best >= 110 and rss_bytes <= 12 * 1024 * 1024
    print("PERF", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "cases"
    if mode == "fuzz":
        sys.exit(run_fuzz())
    if mode == "perf":
        sys.exit(run_perf())
    sys.exit(run_cases())
