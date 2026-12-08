#!/usr/bin/env python3
"""PNX2 comprehensive verification: 60+ malformed classes + valid multi-block,
multi-filter and overlapping back-reference streams, checked against both the
release and ASan/UBSan builds. Uses only the private workspace temp area."""
import json
import os
import random
import struct
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path("/private/tmp/zq-single-pilot-fnsi15nw/N30/tmp/corpus")
TMP.mkdir(parents=True, exist_ok=True)
REL_BIN = ROOT / "imgchunk"
ASAN_BIN = ROOT / "imgchunk_asan"
MAGIC = b"PNX2\r\n\x1a\n"
MASK64 = (1 << 64) - 1
FNV_OFF = 14695981039346656037
FNV_P = 1099511628211

FAILURES = []
MAL_CASES = []
VALID_CASES = []


def be32(v):
    return struct.pack(">I", v & 0xFFFFFFFF)


def chunk(t, data, corrupt_crc=False, crc=None, bad_type=None):
    if isinstance(t, str):
        t = t.encode("ascii")
    if isinstance(data, str):
        data = data.encode("utf-8")
    tt = bad_type if bad_type is not None else t
    c = zlib.crc32(t + data) & 0xFFFFFFFF
    if crc is not None:
        cv = crc
    elif corrupt_crc:
        cv = c ^ 0xDEADBEEF
    else:
        cv = c
    return be32(len(data)) + tt + data + be32(cv)


def pnx(parts, magic=MAGIC):
    return magic + b"".join(parts)


def ihdr(w, h, ct, raw17=None):
    if raw17 is not None:
        return chunk("IHDR", raw17)
    return chunk("IHDR", be32(w) + be32(h) + bytes([8, ct, 0, 0, 0, 0, 0, 0, 0]))


class BitW:
    """LSB-first bit writer matching the PNX2 inner stream."""

    def __init__(self):
        self.acc = 0
        self.n = 0
        self.out = bytearray()

    def bit(self, b):
        self.acc |= (b & 1) << self.n
        self.n += 1
        if self.n == 8:
            self.out.append(self.acc & 0xFF)
            self.acc = 0
            self.n = 0

    def bits(self, v, n):
        for i in range(n):
            self.bit((v >> i) & 1)

    def literal(self, v):
        self.bit(0)
        self.bits(v, 8)

    def match(self, dist, length):
        assert 1 <= dist <= 32768 and 3 <= length <= 258
        self.bit(1)
        self.bits(dist - 1, 15)
        self.bits(length - 3, 8)

    def bytes(self):
        r = bytes(self.out)
        if self.n:
            r += bytes([self.acc & 0xFF])
        return r


def paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def filter_row(tag, cur, prev, bpp):
    out = bytearray(len(cur))
    for x, v in enumerate(cur):
        a = cur[x - bpp] if x >= bpp else 0
        b = prev[x] if prev is not None else 0
        c = prev[x - bpp] if (prev is not None and x >= bpp) else 0
        if tag == 0:
            f = v
        elif tag == 1:
            f = (v - a) & 0xFF
        elif tag == 2:
            f = (v - b) & 0xFF
        elif tag == 3:
            f = (v - ((a + b) >> 1)) & 0xFF
        else:
            f = (v - paeth(a, b, c)) & 0xFF
        out[x] = f
    return bytes(out)


def fnv1a(b):
    h = FNV_OFF
    for x in b:
        h = ((h ^ x) * FNV_P) & MASK64
    return h


def make_image(w, h, ct, pixels, tags=None, plte=None, trns=None, idat_split=1,
               bitstream=None, inner_header=None, before_idat=(), after_idat=(),
               ihdr_chunk=None):
    bpp = {0: 1, 2: 3, 3: 1, 6: 4}[ct]
    stride = w * bpp
    if tags is None:
        tags = [0] * h
    raw = bytearray()
    prev = None
    for y in range(h):
        cur = bytes(pixels[y * stride:(y + 1) * stride])
        raw.append(tags[y])
        raw += filter_row(tags[y], cur, prev, bpp)
        prev = cur
    raw = bytes(raw)
    if bitstream is None:
        bw = BitW()
        for v in raw:
            bw.literal(v)
        bitstream = bw.bytes()
    hdr = inner_header if inner_header is not None else be32(len(raw)) + b"\0\0\0\0"
    payload = hdr + bitstream
    idats = []
    if idat_split <= 1:
        idats = [chunk("IDAT", payload)]
    else:
        step = (len(payload) + idat_split - 1) // idat_split
        for i in range(0, len(payload), step):
            idats.append(chunk("IDAT", payload[i:i + step]))
    parts = [ihdr_chunk or ihdr(w, h, ct)]
    parts.extend(before_idat)
    if plte is not None:
        parts.append(chunk("PLTE", plte))
    if trns is not None:
        parts.append(chunk("tRNS", trns))
    parts.extend(idats)
    parts.extend(after_idat)
    parts.append(chunk("IEND", b""))
    return pnx(parts), raw


def run_decode(binpath, path, dump=None, asan=False):
    cmd = [str(binpath), "decode", str(path)]
    if dump is not None:
        cmd += ["--dump", str(dump)]
    env = dict(os.environ)
    if asan:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1:abort_on_error=0:print_stats=0"
    return subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(ROOT))


def C(name, data, expect):
    MAL_CASES.append((name, data, expect))


def V(name, data, expected_pixels, expect_digest=True):
    VALID_CASES.append((name, data, expected_pixels, expect_digest))


# ---------------------------------------------------------------------------
# Malformed corpus
# ---------------------------------------------------------------------------

# A. magic / framing / truncation
C("empty_file", b"", "BAD_MAGIC")
C("magic_short_4", b"PNX2", "BAD_MAGIC")
C("magic_short_7", MAGIC[:7], "BAD_MAGIC")
C("bad_magic", b"NOPE1234", "BAD_MAGIC")
C("magic_only", MAGIC, "TRUNCATED")
C("partial_chunk_header_1", MAGIC + b"\x00", "TRUNCATED")
C("partial_chunk_header_7", MAGIC + b"\x00" * 7, "TRUNCATED")
C("ihdr_header_no_data", pnx([be32(17) + b"IHDR"]), "TRUNCATED")
C("ihdr_data_truncated", pnx([be32(17) + b"IHDR" + b"\x00" * 10]), "TRUNCATED")
C("ihdr_crc_truncated", MAGIC + be32(17) + b"IHDR" + b"\x00" * 17 + b"\x93\x4d", "TRUNCATED")
C("huge_clen_eof", pnx([be32(0xFFFFFFFF) + b"IHDR" + b"x"]), "TRUNCATED")

# B. CRC corruption
_good_ihdr = ihdr(16, 12, 6)
C("crc_ihdr_flip", pnx([_good_ihdr[:-1] + bytes([_good_ihdr[-1] ^ 0xFF])]), "BAD_CRC")
C("crc_idat_flip", pnx([ihdr(1, 1, 0),
                        chunk("IDAT", be32(2) + b"\0\0\0\0", corrupt_crc=True),
                        chunk("IEND", b"")]), "BAD_CRC")
C("crc_iend_flip", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                        chunk("IEND", b"", corrupt_crc=True)]), "BAD_CRC")
_aux = chunk(b"auxl", b"hello world")
_aux_bad = bytearray(chunk(b"auxl", b"hello world"))
_aux_bad[8] ^= 0x01  # flip first data byte without recomputing CRC
C("crc_aux_data_flip", pnx([ihdr(1, 1, 0), bytes(_aux_bad),
                            chunk("IDAT", be32(2) + b"\0\0\0\0"), chunk("IEND", b"")]), "BAD_CRC")
C("crc_plte_flip", pnx([ihdr(2, 1, 3), chunk("PLTE", bytes(9), corrupt_crc=True),
                       chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CRC")

# C. chunk order / structure
C("first_chunk_idat", pnx([chunk("IDAT", b"x"), chunk("IEND", b"")]), "BAD_CHUNK")
C("first_chunk_iend", pnx([chunk("IEND", b"")]), "BAD_CHUNK")
C("first_chunk_unknown_upper", pnx([chunk("FOOO", b"x")]), "BAD_CHUNK")
C("first_chunk_lower_aux", pnx([chunk(b"zzzz", b"x"), chunk("IEND", b"")]), "BAD_CHUNK")
C("duplicate_ihdr", pnx([ihdr(1, 1, 0), ihdr(1, 1, 0),
                          chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("unknown_critical_upper", pnx([ihdr(1, 1, 0), chunk("XXXX", b"y"),
                                 chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("chunk_type_digit", pnx([ihdr(1, 1, 0), chunk(b"X1YZ", b"y"),
                          chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("idat_nonconsecutive_aux", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                                 chunk(b"zztx", b"q"), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                                 chunk("IEND", b"")]), "BAD_CHUNK")
C("plte_after_idat", pnx([ihdr(2, 1, 3), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                          chunk("PLTE", bytes(3)), chunk("IEND", b"")]), "BAD_PLTE")
C("trns_after_idat", pnx([ihdr(2, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                          chunk("tRNS", be32(0)[:2]), chunk("IEND", b"")]), "BAD_TRNS")
C("iend_with_data", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                         chunk("IEND", b"\x00")]), "BAD_CHUNK")
C("missing_iend_eof", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0")]), "TRUNCATED")
C("trailing_one_byte", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                            chunk("IEND", b"")]) + b"\x00", "TRAILING_BYTES")
C("trailing_full_chunk", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                              chunk("IEND", b""), chunk("zzzz", b"tail")]), "TRAILING_BYTES")
C("trailing_partial_header", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0\0\0\2\0\0\0\0"),
                                  chunk("IEND", b"")]) + b"\x00\x01\x02", "TRAILING_BYTES")

# D. IHDR content / bomb
C("ihdr_len_16", pnx([chunk("IHDR", be32(1) + be32(1) + bytes([8, 0, 0, 0, 0, 0, 0, 0])) ,
                      chunk("IEND", b"")]), "BAD_HEADER")
C("ihdr_len_18", pnx([chunk("IHDR", be32(1) + be32(1) + bytes([8, 0, 0, 0, 0, 0, 0, 0, 0, 0])),
                      chunk("IEND", b"")]), "BAD_HEADER")
for badbd in (0, 1, 16):
    raw17 = be32(1) + be32(1) + bytes([badbd, 0, 0, 0, 0, 0, 0, 0, 0])
    C("ihdr_bad_bitdepth_%d" % badbd, pnx([chunk("IHDR", raw17), chunk("IEND", b"")]), "BAD_HEADER")
for badct in (1, 4, 5, 7, 9, 255):
    raw17 = be32(1) + be32(1) + bytes([8, badct, 0, 0, 0, 0, 0, 0, 0])
    C("ihdr_bad_color_type_%d" % badct, pnx([chunk("IHDR", raw17), chunk("IEND", b"")]), "BAD_HEADER")
C("ihdr_w_zero", pnx([ihdr(0, 1, 0), chunk("IEND", b"")]), "BAD_HEADER")
C("ihdr_h_zero", pnx([ihdr(1, 0, 0), chunk("IEND", b"")]), "BAD_HEADER")
for idx, nm in ((10, "comp"), (11, "filter"), (12, "interlace"), (13, "reserved1"), (16, "reserved2")):
    raw17 = bytearray(be32(1) + be32(1) + bytes([8, 0, 0, 0, 0, 0, 0, 0, 0]))
    raw17[idx] = 1
    C("ihdr_bad_%s" % nm, pnx([chunk("IHDR", bytes(raw17)), chunk("IEND", b"")]), "BAD_HEADER")
C("bomb_wmax_ct6", pnx([ihdr(0xFFFFFFFF, 1, 6), chunk("IEND", b"")]), "BOMB_LIMIT")
C("bomb_wrap_w_1g_ct6", pnx([ihdr(0x40000000, 1, 6), chunk("IEND", b"")]), "BOMB_LIMIT")
C("bomb_hmax", pnx([ihdr(1024, 0xFFFFFFFF, 6), chunk("IEND", b"")]), "BOMB_LIMIT")
C("bomb_boundary_64m_plus", pnx([ihdr(16384, 1024, 6), chunk("IEND", b"")]), "BOMB_LIMIT")

# E. PLTE
C("plte_len_0", pnx([ihdr(2, 1, 3), chunk("PLTE", b""), chunk("IEND", b"")]), "BAD_PLTE")
C("plte_len_1", pnx([ihdr(2, 1, 3), chunk("PLTE", b"\x00"), chunk("IEND", b"")]), "BAD_PLTE")
C("plte_len_2", pnx([ihdr(2, 1, 3), chunk("PLTE", b"\x00\x00"), chunk("IEND", b"")]), "BAD_PLTE")
C("plte_len_4", pnx([ihdr(2, 1, 3), chunk("PLTE", bytes(4)), chunk("IEND", b"")]), "BAD_PLTE")
C("plte_len_769", pnx([ihdr(2, 1, 3), chunk("PLTE", bytes(769)), chunk("IEND", b"")]), "BAD_PLTE")
C("plte_for_gray", pnx([ihdr(2, 1, 0), chunk("PLTE", bytes(3)),
                        chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_PLTE")
C("indexed_without_plte", pnx([ihdr(4, 1, 3), chunk("IDAT", b"\0\0\0\5\0\0\0\0"),
                              chunk("IEND", b"")]), "BAD_PLTE")
C("duplicate_plte", pnx([ihdr(2, 1, 3), chunk("PLTE", bytes(3)), chunk("PLTE", bytes(3)),
                         chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_PLTE")

# F. tRNS
C("trns_for_rgba", pnx([ihdr(1, 1, 6), chunk("tRNS", b"\0\0\0\0"),
                        chunk("IDAT", b"\0\0\0\5\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_gray_len1", pnx([ihdr(2, 1, 0), chunk("tRNS", b"\x00"),
                          chunk("IDAT", b"\0\0\0\3\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_gray_len3", pnx([ihdr(2, 1, 0), chunk("tRNS", b"\0\0\0"),
                          chunk("IDAT", b"\0\0\0\3\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_rgb_len2", pnx([ihdr(2, 1, 2), chunk("tRNS", b"\0\0"),
                        chunk("IDAT", b"\0\0\0\4\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_rgb_len7", pnx([ihdr(2, 1, 2), chunk("tRNS", b"\0" * 7),
                        chunk("IDAT", b"\0\0\0\4\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_index_no_plte", pnx([ihdr(2, 1, 3), chunk("tRNS", b"\x01"),
                             chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_index_too_long", pnx([ihdr(2, 1, 3), chunk("PLTE", bytes(3)), chunk("tRNS", b"\0\0"),
                              chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("trns_index_len0", pnx([ihdr(2, 1, 3), chunk("PLTE", bytes(6)), chunk("tRNS", b""),
                          chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")
C("duplicate_trns", pnx([ihdr(2, 1, 0), chunk("tRNS", b"\0\0"), chunk("tRNS", b"\0\0"),
                         chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_TRNS")

# G. meta
C("meta_no_nul", pnx([ihdr(1, 1, 0), chunk("meta", b"abc"),
                      chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_empty_key", pnx([ihdr(1, 1, 0), chunk("meta", b"\0value"),
                         chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_empty_value", pnx([ihdr(1, 1, 0), chunk("meta", b"key\0"),
                           chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_control_char", pnx([ihdr(1, 1, 0), chunk("meta", b"k\x01\0v"),
                            chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_del_char", pnx([ihdr(1, 1, 0), chunk("meta", b"k\x7f\0v"),
                        chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_bad_utf8", pnx([ihdr(1, 1, 0), chunk("meta", b"k\xff\0v"),
                       chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_extra_nul", pnx([ihdr(1, 1, 0), chunk("meta", b"k\0v\0x"),
                         chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")
C("meta_total_over_64k", pnx([ihdr(1, 1, 0), chunk("meta", b"k\0" + b"a" * 65535),
                             chunk("IDAT", b"\0\0\0\2\0\0\0\0"), chunk("IEND", b"")]), "BAD_CHUNK")

# H. inner header / bitstream discipline
C("idat_zero_len", pnx([ihdr(1, 1, 0), chunk("IDAT", b""), chunk("IEND", b"")]), "TRUNCATED")
C("idat_total_7", pnx([ihdr(1, 1, 0), chunk("IDAT", b"\0" * 7), chunk("IEND", b"")]), "TRUNCATED")
C("inner_rawlen_mismatch", pnx([ihdr(4, 1, 0),
                                chunk("IDAT", be32(9) + b"\0\0\0\0"), chunk("IEND", b"")]), "BAD_HEADER")
C("inner_flags_nonzero", pnx([ihdr(1, 1, 0),
                              chunk("IDAT", be32(2) + b"\x01\0\0\0" + b"\0\0\0"),
                              chunk("IEND", b"")]), "BAD_HEADER")
C("inner_pad_nonzero", pnx([ihdr(1, 1, 0),
                           chunk("IDAT", be32(2) + b"\0\0\0\x01" + b"\0\0\0"),
                           chunk("IEND", b"")]), "BAD_HEADER")


def bitfile(name, w, h, ct, raw_expected, bw, bs_extra=b"", mutate_last_pad=False,
           hdr_raw=None, split=1):
    bs = bw.bytes()
    if mutate_last_pad and bs:
        bs = bs[:-1] + bytes([bs[-1] | 0x80])
    payload = (hdr_raw if hdr_raw is not None else be32(raw_expected) + b"\0\0\0\0") + bs + bs_extra
    idats = [chunk("IDAT", payload)] if split == 1 else [
        chunk("IDAT", payload[i:i + (len(payload) + split - 1) // split])
        for i in range(0, len(payload), (len(payload) + split - 1) // split)]
    data = pnx([ihdr(w, h, ct)] + idats + [chunk("IEND", b"")])
    C(name, data, None)  # expected filled by caller via return? handled below


# dist>out_pos at position 0
_bw = BitW(); _bw.match(1, 3)
C("bs_dist_beyond_start", pnx([ihdr(1, 1, 0),
                               chunk("IDAT", be32(2) + b"\0\0\0\0" + _bw.bytes()),
                               chunk("IEND", b"")]), "BAD_BITSTREAM")

# literal then match exceeding declared length
_bw = BitW(); _bw.literal(0); _bw.match(1, 3)
C("bs_copy_exceeds_rawlen", pnx([ihdr(1, 1, 0),
                                 chunk("IDAT", be32(2) + b"\0\0\0\0" + _bw.bytes()),
                                 chunk("IEND", b"")]), "BAD_BITSTREAM")

# nonzero tail padding bits
_bw = BitW()
for _ in range(2):
    _bw.literal(0)
_bs = _bw.bytes()
_bs_bad = _bs[:-1] + bytes([_bs[-1] | 0x80])
C("bs_unclean_padding", pnx([ihdr(1, 1, 0),
                             chunk("IDAT", be32(2) + b"\0\0\0\0" + _bs_bad),
                             chunk("IEND", b"")]), "BAD_BITSTREAM")

# extra unconsumed trailing byte
C("bs_extra_trailing_byte", pnx([ihdr(1, 1, 0),
                                 chunk("IDAT", be32(2) + b"\0\0\0\0" + _bs + b"\x00"),
                                 chunk("IEND", b"")]), "BAD_BITSTREAM")

# truncated mid-symbol bitstream
_bw = BitW()
for _ in range(3):
    _bw.literal(0)
_bw.match(300, 10)
_full = _bw.bytes()
C("bs_truncated_midstream", pnx([ihdr(8, 1, 0),
                                 chunk("IDAT", be32(9) + b"\0\0\0\0" + _full[:4]),
                                 chunk("IEND", b"")]), "TRUNCATED")

# huge back-distance relative to output position
_bw = BitW()
for i in range(100):
    _bw.literal(i & 0xFF)
_bw.match(32768, 3)
C("bs_dist_too_far", pnx([ihdr(200, 1, 0),
                          chunk("IDAT", be32(201) + b"\0\0\0\0" + _bw.bytes()),
                          chunk("IEND", b"")]), "BAD_BITSTREAM")

# I. filter tags
for tag in (5, 9, 255):
    _bw = BitW()
    _bw.literal(tag)  # filter tag byte of the single row
    for v in (1, 2, 3, 4):
        _bw.literal(v)
    C("bad_filter_tag_%d" % tag, pnx([ihdr(4, 1, 0),
                                      chunk("IDAT", be32(5) + b"\0\0\0\0" + _bw.bytes()),
                                      chunk("IEND", b"")]), "BAD_FILTER")

# J. palette index out of range
_bw = BitW()
_bw.literal(0)
for v in (0, 1, 2, 9):
    _bw.literal(v)
C("bad_index_9_of_4", pnx([ihdr(4, 1, 3), chunk("PLTE", bytes(12)),
                           chunk("IDAT", be32(5) + b"\0\0\0\0" + _bw.bytes()),
                           chunk("IEND", b"")]), "BAD_INDEX")
_bw = BitW(); _bw.literal(0); _bw.literal(2)
C("bad_index_eq_entries", pnx([ihdr(1, 1, 3), chunk("PLTE", bytes(6)),
                               chunk("IDAT", be32(2) + b"\0\0\0\0" + _bw.bytes()),
                               chunk("IEND", b"")]), "BAD_INDEX")

# ---------------------------------------------------------------------------
# Valid semantic cases (pixel-exact + digest)
# ---------------------------------------------------------------------------

def add_valid_builtin(name, w, h, ct, px, **kw):
    data, raw = make_image(w, h, ct, px, **kw)
    V(name, data, px)

add_valid_builtin("valid_gray_filters_multiidat", 7, 6, 0,
                  bytes((i * 13 + 1) & 0xFF for i in range(7 * 6)),
                  tags=[0, 1, 2, 3, 4, 0], idat_split=3,
                  before_idat=[chunk(b"auxl", b"gray-aux")])
add_valid_builtin("valid_rgb_filters_meta_trns", 8, 6, 2,
                  bytes((i * 29 + 3) & 0xFF for i in range(8 * 6 * 3)),
                  tags=[0, 1, 2, 3, 4, 2], idat_split=2,
                  trns=b"\x00\x00\x00\xFF\x00\xFF",
                  after_idat=[chunk("meta", "author\0pixel-gateway".encode())])
_plte4 = bytes([0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255])
add_valid_builtin("valid_indexed_filters_trns", 6, 4, 3,
                  bytes(i % 4 for i in range(24)),
                  tags=[0, 1, 2, 3], plte=_plte4, trns=b"\xff\x00\x80\x40",
                  idat_split=5, after_idat=[chunk(b"zztx", b"\x01\x02")])
add_valid_builtin("valid_rgba_paeth_multidat_meta", 9, 7, 6,
                  bytes((i * 7) & 0xFF for i in range(9 * 7 * 4)),
                  tags=[4, 3, 2, 1, 0, 4, 3], idat_split=7,
                  after_idat=[chunk("meta", "k\0v"),
                              chunk("meta", "单位\0值".encode("utf-8"))])
add_valid_builtin("valid_plte768_boundary", 16, 2, 3,
                  bytes(i % 256 for i in range(32)),
                  plte=bytes((i * 17) & 0xFF for i in range(768)), idat_split=1)
# 64 KiB total meta boundary (single meta payload exactly 65536 bytes)
_bigmeta = chunk("meta", b"k\0" + b"a" * 65534)
add_valid_builtin("valid_meta_64k_boundary", 4, 1, 0, bytes([1, 2, 3, 4]),
                  after_idat=[_bigmeta])

# Hand-crafted overlapping back-reference streams.
# V-overlap: raw_len=21 for 20 gray pixels in one row; match dist=4 len=16.
bw = BitW()
R = bytearray([0])  # filter tag (None)
bw.literal(0)       # encode the tag byte
for v in (0x41, 0x42, 0x43, 0x44):
    bw.literal(v)
    R.append(v)
bw.match(4, 16)
sim = bytearray(R)
out_pos = len(sim)  # 5
for _ in range(16):
    sim.append(sim[out_pos - 4]); out_pos += 1
R = bytes(sim)
data = pnx([ihdr(20, 1, 0), chunk("IDAT", be32(len(R)) + b"\0\0\0\0" + bw.bytes()),
            chunk("IEND", b"")])
V("valid_overlap_match_dist4_len16", data, R[1:])

# V-run: dist=1 len=258 repeated byte.
bw = BitW(); bw.literal(0); bw.literal(0xAB); bw.match(1, 258)
R = bytes([0, 0xAB] + [0xAB] * 258)
data = pnx([ihdr(259, 1, 0), chunk("IDAT", be32(len(R)) + b"\0\0\0\0" + bw.bytes()),
            chunk("IEND", b"")])
V("valid_overlap_run_dist1_len258", data, R[1:])

# V-maxdist: 32768 distance back-reference at out_pos==32768.
bw = BitW(); bw.literal(0)  # tag at raw[0]
for i in range(32767):
    bw.literal((i * 31 + 7) & 0xFF)  # raw[1..32767]
bw.match(32768, 3)  # copies raw[0..2]
R = bytearray([0])
for i in range(32767):
    R.append((i * 31 + 7) & 0xFF)
R += bytes([R[0], R[1], R[2]])
R = bytes(R)
data = pnx([ihdr(len(R) - 1, 1, 0), chunk("IDAT", be32(len(R)) + b"\0\0\0\0" + bw.bytes()),
            chunk("IEND", b"")])
V("valid_max_distance_32768", data, R[1:])

# Multi-IDAT split of a C-encoded file (re-split its single IDAT payload into 4).
temp_raw = TMP / "ct.raw"
temp_raw.write_bytes(bytes((i * 11) & 255 for i in range(16 * 12 * 4)))
enc = subprocess.run([str(REL_BIN), "encode", "16", "12", "6", str(temp_raw),
                      str(TMP / "ct.pnx")], capture_output=True, text=True, cwd=str(ROOT))
assert enc.returncode == 0, enc.stderr
orig = (TMP / "ct.pnx").read_bytes()
_parts = [MAGIC]
_payload = b""
_off = 8
while _off < len(orig):
    _ln = struct.unpack(">I", orig[_off:_off + 4])[0]
    _t = orig[_off + 4:_off + 8]
    _d = orig[_off + 8:_off + 8 + _ln]
    if _t == b"IDAT":
        _payload = _d
    elif _t in (b"IHDR", b"PLTE", b"tRNS"):
        _parts.append(orig[_off:_off + 12 + _ln])
    _off += 12 + _ln
_step = (len(_payload) + 3) // 4
for _i in range(0, len(_payload), _step):
    _parts.append(chunk("IDAT", _payload[_i:_i + _step]))
_parts.append(chunk("IEND", b""))
V("valid_resplit_multi_idat", pnx(_parts[1:], magic=MAGIC), temp_raw.read_bytes())


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def sanitizer_clean(stderr):
    markers = ("AddressSanitizer", "UndefinedBehaviorSanitizer", "runtime error:",
               "SUMMARY: AddressSanitizer", "SUMMARY: UndefinedBehaviorSanitizer",
               "ERROR: LeakSanitizer")
    return not any(m in stderr for m in markers)


def main():
    if not REL_BIN.exists():
        print("missing %s; run make first" % REL_BIN)
        return 2
    mal_pass = 0
    asan_mal_checked = 0
    for name, data, expect in MAL_CASES:
        p = TMP / (name + ".pnx")
        p.write_bytes(data)
        r = run_decode(REL_BIN, p)
        code = None
        try:
            code = json.loads(r.stdout).get("error")
        except Exception:
            code = "<bad-json:%r>" % r.stdout[:120]
        if r.returncode != 1 or code != expect:
            FAILURES.append("MAL %-28s expected=%-16s got=%s rc=%s stderr=%s"
                            % (name, expect, code, r.returncode, r.stderr[:160]))
        else:
            mal_pass += 1

    # ASan/UBSan sweep over every malformed case.
    if ASAN_BIN.exists():
        for name, data, expect in MAL_CASES:
            p = TMP / (name + ".pnx")
            p.write_bytes(data)
            r = run_decode(ASAN_BIN, p, asan=True)
            asan_mal_checked += 1
            if r.returncode < 0 or not sanitizer_clean(r.stderr):
                FAILURES.append("ASAN-MAL %-28s rc=%s stderr=%s"
                                % (name, r.returncode, r.stderr[:400]))

    # Valid cases: pixel-exact dump + digest on release; ASan dump compare.
    val_pass = 0
    for name, data, expected_px, check_digest in VALID_CASES:
        p = TMP / ("v_" + name + ".pnx")
        d = TMP / ("v_" + name + ".raw")
        p.write_bytes(data)
        if d.exists():
            d.unlink()
        r = run_decode(REL_BIN, p, dump=d)
        if r.returncode != 0:
            FAILURES.append("VAL %-28s decode rc=%s out=%s err=%s"
                            % (name, r.returncode, r.stdout[:200], r.stderr[:200]))
            continue
        try:
            info = json.loads(r.stdout)
        except Exception:
            FAILURES.append("VAL %-28s bad json %r" % (name, r.stdout[:120]))
            continue
        got = d.read_bytes() if d.exists() else b""
        if got != expected_px:
            FAILURES.append("VAL %-28s pixel mismatch got=%d want=%d"
                            % (name, len(got), len(expected_px)))
            continue
        if check_digest and info.get("pixel_digest") != "%016x" % fnv1a(expected_px):
            FAILURES.append("VAL %-28s digest %s != %016x"
                            % (name, info.get("pixel_digest"), fnv1a(expected_px)))
            continue
        val_pass += 1
        if ASAN_BIN.exists():
            da = TMP / ("va_" + name + ".raw")
            if da.exists():
                da.unlink()
            ra = run_decode(ASAN_BIN, p, dump=da, asan=True)
            if ra.returncode != 0 or not sanitizer_clean(ra.stderr):
                FAILURES.append("ASAN-VAL %-28s rc=%s stderr=%s"
                                % (name, ra.returncode, ra.stderr[:400]))
            elif da.read_bytes() != expected_px:
                FAILURES.append("ASAN-VAL %-28s pixel mismatch" % name)

    # Random mutation fuzz under ASan.
    fuzz_bases = []
    for name, data, _px, _d in VALID_CASES[:6]:
        fuzz_bases.append(data)
    rng = random.Random(20261209)
    fuzz_n = 240
    for i in range(fuzz_n):
        base = bytearray(rng.choice(fuzz_bases))
        mode = rng.randrange(4)
        if mode == 0 and base:  # flip random bytes
            for _ in range(rng.randint(1, 6)):
                base[rng.randrange(len(base))] ^= rng.randrange(256)
        elif mode == 1 and base:  # truncate
            del base[rng.randrange(len(base)):]
        elif mode == 2:  # insert garbage
            pos = rng.randrange(len(base) + 1)
            base[pos:pos] = bytes(rng.randrange(256) for _ in range(rng.randint(1, 24)))
        else:  # mutate length fields / chunk headers
            if len(base) > 12:
                off = rng.choice([8, 8 + 12, 20]) if len(base) > 32 else 8
                if off + 4 <= len(base):
                    struct.pack_into(">I", base, off, rng.choice(
                        [0, 1, 7, 8, 17, 100, 0xFFFFFFFF, rng.randrange(0, 4000)]))
        p = TMP / "fuzz.pnx"
        p.write_bytes(bytes(base))
        r = run_decode(ASAN_BIN, p, asan=True)
        if r.returncode < 0 or not sanitizer_clean(r.stderr):
            FAILURES.append("FUZZ #%d rc=%s stderr=%s data=%s"
                            % (i, r.returncode, r.stderr[:500], bytes(base[:80]).hex()))

    print("malformed cases: %d passed / %d total" % (mal_pass, len(MAL_CASES)))
    print("asan malformed sweep: %d cases" % asan_mal_checked)
    print("valid cases: %d passed / %d total (release+asan)" % (val_pass, len(VALID_CASES)))
    print("fuzz iterations: %d (ASan/UBSan)" % fuzz_n)
    if FAILURES:
        print("\nFAILURES (%d):" % len(FAILURES))
        for f in FAILURES:
            print(" -", f)
        return 1
    print("CORPUS ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
