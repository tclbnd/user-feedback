#!/usr/bin/env python3
"""Exhaustive PCX3 repair verification.

Covers 70+ malformed container inputs (every specification error code),
exact golden results for a valid multi-block file containing compressed
blocks, VLAN frames and cross-flow reassembly (including out-of-order
fragments and flow-slot reuse), plus randomized mutation fuzzing under the
ASan+UBSan diagnostic build.

Run:
    python3 -B tests/test_verify.py            # release + asan (if built)
    python3 -B -m unittest tests.test_verify   # via unittest
"""
import json
import os
import random
import struct
import subprocess
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / "netpcap"
ASAN = ROOT / "netpcap_asan"

TS_MAX = 4102444800000000000
HEADER_SIZE = 32
BLOCK_HDR_SIZE = 24
FRAME_HDR_SIZE = 24
FNV_OFF = 14695981039346656037
FNV_PRIME = 1099511628211
MASK64 = (1 << 64) - 1

SAN_MARKERS = ("AddressSanitizer", "UndefinedBehaviorSanitizer",
               "runtime error:", "SUMMARY: AddressSanitizer",
               "SUMMARY: UndefinedBehaviorSanitizer")


# ---------------------------------------------------------------- builders

def fnv_update(h, data):
    for b in data:
        h = ((h ^ b) * FNV_PRIME) & MASK64
    return h


def fnv_packet(h, link, payload):
    return fnv_update(h, struct.pack("<HI", link, len(payload)) + bytes(payload))


def crc32(b):
    return zlib.crc32(bytes(b)) & 0xFFFFFFFF


def frame(ts=1000, link=1, pflags=0, orig_len=None, cap_len=None,
          flow_id=0, payload=b""):
    payload = bytes(payload)
    cap = len(payload) if cap_len is None else cap_len
    orig = cap if orig_len is None else orig_len
    return struct.pack("<QHHIII", ts, link, pflags, orig, cap, flow_id) + payload


def frag_payload(off, data, reserved=0):
    return struct.pack("<II", off, reserved) + bytes(data)


def frag_frame(off, data, *, more=0, flow=1, ts=1000, link=1,
               extra_flags=0, reserved=0, cap_len=None):
    pflags = 0x0001 | (0x0002 if more else 0) | extra_flags
    return frame(ts=ts, link=link, pflags=pflags, flow_id=flow,
                 payload=frag_payload(off, data, reserved), cap_len=cap_len)


def vlan_payload(tpid=0x8100, vid=1, body=b""):
    return struct.pack(">HH", tpid, vid & 0x0FFF) + bytes(body)


def lz_encode_elements(elements):
    """Encode element list: ('L', byte) or ('M', dist, mlen)."""
    out = bytearray()
    i, n = 0, len(elements)
    while i < n:
        ctrl = 0
        body = bytearray()
        bits = 0
        while bits < 8 and i < n:
            el = elements[i]
            i += 1
            if el[0] == "L":
                body.append(el[1] & 0xFF)
            else:
                _, dist, mlen = el
                token = ((dist - 1) << 4) | ((mlen - 3) & 0xF)
                body += struct.pack("<H", token)
                ctrl |= 1 << bits
            bits += 1
        out.append(ctrl)
        out += body
    return bytes(out)


def lz_compress_data(data):
    """Greedy LZ77 encoder modelling the decoder's byte-wise overlap copy.
    Returns (compressed_bytes, decompressed_bytes)."""
    data = bytes(data)
    elements = []
    buf = bytearray()
    i, n = 0, len(data)
    while i < n:
        best = None
        for dist in range(1, min(i, 4096) + 1):
            for mlen in range(18, 2, -1):
                if i + mlen > n:
                    continue
                tmp = bytearray(buf)
                src = i - dist
                for k in range(mlen):
                    tmp.append(tmp[src + k])
                if bytes(tmp[i:i + mlen]) == data[i:i + mlen]:
                    best = (dist, mlen)
                    break
            if best:
                break
        if best:
            dist, mlen = best
            elements.append(("M", dist, mlen))
            src = i - dist
            for k in range(mlen):
                buf.append(buf[src + k])
            i += mlen
        else:
            elements.append(("L", data[i]))
            buf.append(data[i])
            i += 1
    return lz_encode_elements(elements), bytes(buf)


def pcx_header(*, magic=b"PCX3", version=3, flags=0, snaplen=1500,
                block_count=1, max_flows=16, reserved=0, hdr_crc=None):
    no_crc = struct.pack("<4sHHIIIQ", magic, version, flags, snaplen,
                         block_count, max_flows, reserved)
    c = crc32(no_crc) if hdr_crc is None else hdr_crc
    return no_crc + struct.pack("<I", c)


def pcx_block(uncomp, *, codec=0, comp=None, pkt_count=1, magic=b"PKBK",
              codec_val=None, reserved=0, comp_len=None, uncomp_len=None,
              crc=None):
    uncomp = bytes(uncomp)
    if comp is None:
        comp = uncomp
    comp = bytes(comp)
    if codec_val is None:
        codec_val = codec
    cl = len(comp) if comp_len is None else comp_len
    ul = len(uncomp) if uncomp_len is None else uncomp_len
    c = crc32(uncomp) if crc is None else crc
    return struct.pack("<4sHHIIII", magic, codec_val, reserved, cl, ul,
                       pkt_count, c) + comp


def simple_raw_file(payload=b"hello-ethernet-frame-0123456789", **hkw):
    rec = frame(ts=1000, link=1, payload=payload)
    hkw.setdefault("block_count", 1)
    return pcx_header(**hkw) + pcx_block(rec, pkt_count=1)


def mutate_byte(data, pos, xor=0xFF):
    b = bytearray(data)
    b[pos] ^= xor
    return bytes(b)


# ---------------------------------------------------------------- case table

CASES = []


def add(name, data, expected):
    CASES.append((name, data, expected))


# --- file / header level -------------------------------------------------
add("empty_file", b"", "TRUNCATED")
add("one_byte", b"\x00", "TRUNCATED")
add("header_31_bytes", b"PCX3" + b"\x00" * 27, "TRUNCATED")
add("bad_magic", b"NOPE" + b"\x00" * 28, "BAD_MAGIC")
add("bad_magic_2", b"pcx3" + pcx_header()[4:], "BAD_MAGIC")
add("bad_version_2",
    pcx_header(version=2) + pcx_block(frame(), pkt_count=1), "BAD_VERSION")
add("bad_version_4",
    pcx_header(version=4) + pcx_block(frame(), pkt_count=1), "BAD_VERSION")
add("bad_flags_bit1",
    pcx_header(flags=2) + pcx_block(frame(), pkt_count=1), "BAD_FLAGS")
add("bad_flags_high",
    pcx_header(flags=0x8000) + pcx_block(frame(), pkt_count=1), "BAD_FLAGS")
add("bad_flags_all",
    pcx_header(flags=0xFFFF) + pcx_block(frame(), pkt_count=1), "BAD_FLAGS")
add("snaplen_too_small",
    pcx_header(snaplen=63) + pcx_block(frame(), pkt_count=1), "BAD_HEADER")
add("snaplen_zero",
    pcx_header(snaplen=0) + pcx_block(frame(), pkt_count=1), "BAD_HEADER")
add("snaplen_too_large",
    pcx_header(snaplen=65536) + pcx_block(frame(), pkt_count=1), "BAD_HEADER")
add("block_count_zero",
    pcx_header(block_count=0), "BAD_HEADER")
add("block_count_too_large",
    pcx_header(block_count=4097), "BAD_HEADER")
add("max_flows_zero",
    pcx_header(max_flows=0) + pcx_block(frame(), pkt_count=1), "BAD_HEADER")
add("max_flows_too_large",
    pcx_header(max_flows=1025) + pcx_block(frame(), pkt_count=1), "BAD_HEADER")
add("reserved_nonzero",
    pcx_header(reserved=1) + pcx_block(frame(), pkt_count=1), "BAD_HEADER")
add("header_crc_wrong_field",
    pcx_header(hdr_crc=0x12345678) + pcx_block(frame(), pkt_count=1), "BAD_CRC")
add("header_crc_corrupted_byte",
    mutate_byte(simple_raw_file(), 30), "BAD_CRC")
add("trailing_one_byte", simple_raw_file() + b"\x00", "TRAILING_DATA")
add("trailing_many_bytes", simple_raw_file() + b"\xaa" * 100, "TRAILING_DATA")
add("block_header_truncated", pcx_header() + b"PKBK\x00\x00", "TRUNCATED")
add("block_magic_bad",
    pcx_header() + pcx_block(frame(), magic=b"XXXX", pkt_count=1),
    "BAD_BLOCK_MAGIC")
add("codec_unknown",
    pcx_header(flags=1) + pcx_block(frame(), codec_val=7, pkt_count=1),
    "BAD_CODEC")
add("codec_lz_without_global_flag",
    pcx_header(flags=0) + pcx_block(frame(), codec=1, comp=b"\x00",
                                   uncomp_len=1, pkt_count=1, crc=0),
    "BAD_CODEC")
add("block_reserved_nonzero",
    pcx_header() + pcx_block(frame(), reserved=1, pkt_count=1),
    "BAD_BLOCK_HEADER")
add("comp_len_zero",
    pcx_header() + pcx_block(frame(), comp_len=0, pkt_count=1, crc=0),
    "BAD_LENGTH")
add("comp_len_too_large",
    pcx_header() + pcx_block(frame(), comp_len=1 << 20, pkt_count=1, crc=0),
    "BAD_LENGTH")
add("uncomp_len_zero",
    pcx_header() + pcx_block(frame(), uncomp_len=0, pkt_count=1, crc=0),
    "BAD_LENGTH")
add("uncomp_len_too_large",
    pcx_header() + pcx_block(frame(), uncomp_len=1 << 20, pkt_count=1, crc=0),
    "BAD_LENGTH")
add("raw_length_mismatch",
    pcx_header() + pcx_block(b"1234", comp=b"12345678", codec=0,
                            comp_len=8, uncomp_len=4, pkt_count=1, crc=0),
    "BAD_LENGTH")
add("bomb_ratio_33x",
    pcx_header(flags=1) + pcx_block(b"", comp=b"\x00", codec=1,
                                   comp_len=1, uncomp_len=1048576,
                                   pkt_count=1, crc=0), "BOMB_LIMIT")
add("bomb_ratio_exact_32_then_bad_lz",
    pcx_header(flags=1) + pcx_block(b"", comp=b"\x00\x00", codec=1,
                                   comp_len=2, uncomp_len=64,
                                   pkt_count=1, crc=0), "BAD_LZ")
add("pkt_count_zero",
    pcx_header() + pcx_block(frame(), pkt_count=0), "BAD_BLOCK_HEADER")
add("pkt_count_too_large",
    pcx_header() + pcx_block(frame(), pkt_count=4097), "BAD_BLOCK_HEADER")
add("block_payload_truncated",
    pcx_header() + struct.pack("<4sHHIIII", b"PKBK", 0, 0, 100, 100, 1, 0)
    + b"short", "TRUNCATED")
add("block_crc_mismatch",
    mutate_byte(simple_raw_file(), len(pcx_header()) + BLOCK_HDR_SIZE + FRAME_HDR_SIZE + 3),
    "BAD_CRC")
add("block_crc_field_wrong",
    pcx_header() + pcx_block(frame(), pkt_count=1, crc=0xDEADBEEF), "BAD_CRC")

# --- LZ stream cases ------------------------------------------------------
# Hand-crafted malformed LZ streams (codec=1, global flags bit0 set).

def lz_file(comp, uncomp_len, *, pkt_count=1, crc=0):
    return pcx_header(flags=1, block_count=1) + pcx_block(
        b"", comp=comp, codec=1, comp_len=len(comp),
        uncomp_len=uncomp_len, pkt_count=pkt_count, crc=crc)


add("lz_dist_before_start",
    # First element is a match (ctrl bit0=1) with dist=1 at op=0.
    lz_file(bytes([0x01, 0x0F, 0x00]), 10), "BAD_LZ")
# ctrl=0x02 -> bit0 literal 'A'; bit1 match token 0x4F => dist=5 at op=1.
add("lz_dist_too_far",
    lz_file(bytes([0x02, 0x41, 0x4F, 0x00]), 19), "BAD_LZ")
# match length overruns uncomp_len: first literal then match len 18 with
# uncomp_len=5 -> op=1, 1+18>5.
add("lz_match_overrun",
    lz_file(bytes([0x02, 0x41, 0x0F, 0x00]), 5), "BAD_LZ")
# input exhausted before reaching uncomp_len: two literals only, want 10.
add("lz_early_eof",
    lz_file(bytes([0x00, 0x41, 0x42]), 10), "BAD_LZ")
# leftover bytes after reaching uncomp_len: one literal produces 1 byte but
# comp has extra trailing byte.
add("lz_trailing_input",
    lz_file(bytes([0x00, 0x41, 0x99]), 1), "BAD_LZ")
# truncated token (only one token byte present).
add("lz_truncated_token",
    lz_file(bytes([0x02, 0x41, 0x0F]), 19), "BAD_LZ")
# empty compressed input is rejected at block-length validation (comp_len
# must be >= 1); the decoder never reaches the bitstream.
add("lz_comp_len_zero",
    lz_file(b"", 10), "BAD_LENGTH")
# ctrl says match but no token bytes at all.
add("lz_match_no_token",
    lz_file(bytes([0x01]), 10), "BAD_LZ")
# valid overlapping (RLE-style) match inside a real frame record:
# highly repetitive payload forces the encoder to emit dist/len matches.
_rle_rec = frame(ts=1000, link=1, payload=b"ABCD" * 50 + b"TAIL")
_rle_comp, _rle_out = lz_compress_data(_rle_rec)
assert _rle_out == _rle_rec
add("lz_valid_overlap_match",
    pcx_header(flags=1) + pcx_block(_rle_rec, comp=_rle_comp, codec=1,
                                   pkt_count=1), "OK")
# valid all-literal LZ block carrying a real frame.
_lit_rec = frame(ts=42, link=101, payload=b"lz-literal-frame-payload")
_lit_comp = lz_compress_data(_lit_rec)[0]
add("lz_valid_literals",
    pcx_header(flags=1) + pcx_block(_lit_rec, comp=_lit_comp, codec=1,
                                   pkt_count=1), "OK")

# --- frame attribute cases ------------------------------------------------
_good = simple_raw_file()
add("ts_too_large",
    pcx_header() + pcx_block(frame(ts=TS_MAX + 1, payload=b"x"), pkt_count=1),
    "BAD_TIMESTAMP")
add("ts_exact_max_ok",
    pcx_header() + pcx_block(frame(ts=TS_MAX, payload=b"x"), pkt_count=1),
    "OK")
add("ts_nonmonotonic_in_block",
    pcx_header() + pcx_block(
        frame(ts=2000, payload=b"a") + frame(ts=1000, payload=b"b"),
        pkt_count=2), "BAD_TIMESTAMP")
add("ts_nonmonotonic_across_blocks",
    pcx_header(block_count=2)
    + pcx_block(frame(ts=5000, payload=b"a"), pkt_count=1)
    + pcx_block(frame(ts=4000, payload=b"b"), pkt_count=1),
    "BAD_TIMESTAMP")
add("ts_equal_monotonic_ok",
    pcx_header() + pcx_block(
        frame(ts=1000, payload=b"a") + frame(ts=1000, payload=b"b"),
        pkt_count=2), "OK")
add("linktype_0",
    pcx_header() + pcx_block(frame(link=0, payload=b"x"), pkt_count=1),
    "BAD_LINKTYPE")
add("linktype_2",
    pcx_header() + pcx_block(frame(link=2, payload=b"x"), pkt_count=1),
    "BAD_LINKTYPE")
add("linktype_113_ok",
    pcx_header() + pcx_block(frame(link=113, payload=b"linux-sll"), pkt_count=1),
    "OK")
add("linktype_101_ok",
    pcx_header() + pcx_block(frame(link=101, payload=b"raw-ip"), pkt_count=1),
    "OK")
add("pktflag_bit3",
    pcx_header() + pcx_block(frame(pflags=0x0008, payload=b"x"), pkt_count=1),
    "BAD_PKT_FLAGS")
add("pktflag_bit15",
    pcx_header() + pcx_block(frame(pflags=0x8000, payload=b"x"), pkt_count=1),
    "BAD_PKT_FLAGS")
add("more_without_frag",
    pcx_header() + pcx_block(frame(pflags=0x0002, payload=b"x"), pkt_count=1),
    "BAD_FRAG")
add("vlan_on_rawip",
    pcx_header() + pcx_block(
        frame(link=101, pflags=0x0004, payload=vlan_payload()), pkt_count=1),
    "BAD_PKT_FLAGS")
add("vlan_on_sll",
    pcx_header() + pcx_block(
        frame(link=113, pflags=0x0004, payload=vlan_payload()), pkt_count=1),
    "BAD_PKT_FLAGS")
add("orig_lt_cap",
    pcx_header() + pcx_block(
        frame(orig_len=10, cap_len=20, payload=b"x" * 20), pkt_count=1),
    "BAD_LENGTH")
add("orig_too_large",
    pcx_header() + pcx_block(
        frame(orig_len=1048577, payload=b"x"), pkt_count=1), "BAD_LENGTH")
add("cap_zero",
    pcx_header() + pcx_block(frame(cap_len=0, payload=b""), pkt_count=1),
    "BAD_LENGTH")
add("cap_over_snaplen",
    pcx_header(snaplen=1500) + pcx_block(
        frame(cap_len=1501, payload=b"x" * 1501, orig_len=1501),
        pkt_count=1), "BAD_LENGTH")
add("cap_beyond_block_tail",
    pcx_header(snaplen=65535) + pcx_block(
        frame(cap_len=60000, payload=b"x", orig_len=60000), pkt_count=1),
    "TRUNCATED")
add("frame_header_truncated",
    pcx_header() + pcx_block(b"\x00" * 10, pkt_count=1), "TRUNCATED")
add("trailing_record_bytes",
    pcx_header() + pcx_block(frame(payload=b"x") + b"\x00" * 10, pkt_count=1),
    "TRAILING_RECORD")
add("nonfrag_flowid_nonzero",
    pcx_header() + pcx_block(frame(flow_id=7, payload=b"x"), pkt_count=1),
    "BAD_FRAG")
add("frag_flowid_zero",
    pcx_header() + pcx_block(
        frag_frame(0, b"12345678", more=1, flow=0), pkt_count=1),
    "BAD_FRAG")

# --- VLAN cases -----------------------------------------------------------
add("vlan_too_short",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4, payload=b"\x81\x00"), pkt_count=1),
    "BAD_VLAN")
add("vlan_bad_tpid",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4, payload=vlan_payload(0x8101, 1)), pkt_count=1),
    "BAD_VLAN")
add("vlan_tpid_ipv4",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4, payload=vlan_payload(0x0800, 1)), pkt_count=1),
    "BAD_VLAN")
add("vlan_vid_zero",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4, payload=vlan_payload(0x8100, 0)), pkt_count=1),
    "BAD_VLAN")
add("vlan_vid_4095",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4, payload=vlan_payload(0x8100, 4095)),
        pkt_count=1), "BAD_VLAN")
add("vlan_valid_8100",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4,
              payload=vlan_payload(0x8100, 1, b"vlan-body")), pkt_count=1),
    "OK")
add("vlan_valid_88a8_maxvid",
    pcx_header() + pcx_block(
        frame(link=1, pflags=4,
              payload=vlan_payload(0x88A8, 4094, b"qinq")), pkt_count=1),
    "OK")

# --- fragmentation cases --------------------------------------------------
add("frag_payload_too_short",
    pcx_header() + pcx_block(
        frame(pflags=0x1, flow_id=1, payload=struct.pack("<II", 0, 0)),
        pkt_count=1), "BAD_FRAG")
add("frag_reserved_nonzero",
    pcx_header() + pcx_block(
        frag_frame(0, b"12345678", more=1, reserved=1), pkt_count=1),
    "BAD_FRAG")
add("frag_offset_unaligned",
    pcx_header() + pcx_block(
        frag_frame(7, b"12345678", more=1), pkt_count=1), "BAD_FRAG")
add("frag_end_beyond_64k",
    pcx_header() + pcx_block(
        frag_frame(65528, b"12345678" + b"12345678", more=1), pkt_count=1),
    "BAD_FRAG")
add("frag_more_plen_unaligned",
    pcx_header() + pcx_block(
        frag_frame(0, b"123456789", more=1), pkt_count=1), "BAD_FRAG")
add("frag_interval_overlap",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(0, b"A" * 16, more=1, flow=1, ts=1000)
        + frag_frame(8, b"B" * 16, more=1, flow=1, ts=2000),
        pkt_count=2), "BAD_FRAG")
add("frag_duplicate_final",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(16, b"D" * 8, more=0, flow=1, ts=1000)
        + frag_frame(0, b"E" * 8, more=0, flow=1, ts=2000),
        pkt_count=2), "BAD_FRAG")
add("frag_end_exceeds_declared_total",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(16, b"X" * 8, more=1, flow=1, ts=1000)
        + frag_frame(0, b"Y" * 8, more=0, flow=1, ts=2000),
        pkt_count=2), "BAD_FRAG")
add("flow_limit_exceeded",
    pcx_header(max_flows=2) + pcx_block(
        frag_frame(0, b"12345678", more=1, flow=1, ts=1000)
        + frag_frame(0, b"12345678", more=1, flow=2, ts=2000)
        + frag_frame(0, b"12345678", more=1, flow=3, ts=3000),
        pkt_count=3), "FLOW_LIMIT")
add("incomplete_single_frag",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(0, b"12345678", more=1, flow=1), pkt_count=1),
    "INCOMPLETE_FRAG")
add("incomplete_hole",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(0, b"A" * 8, more=1, flow=1, ts=1000)
        + frag_frame(24, b"C" * 8, more=0, flow=1, ts=2000),
        pkt_count=2), "INCOMPLETE_FRAG")
add("frag_valid_in_order",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(0, b"A" * 8, more=1, flow=1, ts=1000)
        + frag_frame(8, b"B" * 8, more=1, flow=1, ts=2000)
        + frag_frame(16, b"C" * 4, more=0, flow=1, ts=3000),
        pkt_count=3), "OK")
add("frag_valid_out_of_order",
    pcx_header(max_flows=16) + pcx_block(
        frag_frame(8, b"B" * 8, more=1, flow=1, ts=1000)
        + frag_frame(0, b"A" * 8, more=1, flow=1, ts=2000)
        + frag_frame(16, b"D" * 8, more=0, flow=1, ts=3000),
        pkt_count=3), "OK")
add("frag_two_flows_complete",
    pcx_header(max_flows=8) + pcx_block(
        frag_frame(0, b"1" * 8, more=0, flow=1, ts=1000)
        + frag_frame(0, b"2" * 8, more=0, flow=2, ts=2000),
        pkt_count=2), "OK")
add("frag_slot_reuse_after_complete",
    pcx_header(max_flows=2) + pcx_block(
        frag_frame(0, b"first-stream!", more=0, flow=1, ts=1000)
        + frag_frame(0, b"second-stream", more=0, flow=1, ts=2000),
        pkt_count=2), "OK")
add("frag_spans_blocks",
    pcx_header(block_count=2, max_flows=8)
    + pcx_block(frag_frame(0, b"A" * 8, more=1, flow=9, ts=1000),
                pkt_count=1)
    + pcx_block(frag_frame(8, b"B" * 5, more=0, flow=9, ts=2000),
                pkt_count=1), "OK")
add("max_flows_one_reuse",
    pcx_header(max_flows=1) + pcx_block(
        frag_frame(0, b"flow-alpha", more=0, flow=1, ts=1000)
        + frag_frame(0, b"flow-beta!", more=0, flow=2, ts=2000),
        pkt_count=2), "OK")
add("cap_equals_snaplen_boundary",
    pcx_header(snaplen=64) + pcx_block(
        frame(ts=0, link=1, payload=b"Z" * 64, orig_len=64, cap_len=64),
        pkt_count=1), "OK")
add("ts_zero_first_accepted",
    pcx_header() + pcx_block(frame(ts=0, payload=b"zero-ts"), pkt_count=1),
    "OK")
add("global_flags_one_raw_ok",
    pcx_header(flags=1) + pcx_block(frame(ts=1, payload=b"raw-under-flag1"),
                                   pkt_count=1), "OK")
# Maximum block_count (4096) of minimal valid blocks: streaming loop and
# monotonic timestamp chain across the whole file.
_max_blocks = b"".join(
    pcx_block(frame(ts=1000 + i, link=1, payload=b"x"), pkt_count=1)
    for i in range(4096))
add("block_count_max_4096",
    pcx_header(block_count=4096, max_flows=1) + _max_blocks, "OK")


# ---------------------------------------------------------------- golden file

def build_golden():
    """Valid multi-block file: raw + LZ block, VLAN, 3 reassembled flows."""
    h = pcx_header(flags=1, snaplen=4096, block_count=3, max_flows=8)

    p1 = b"nonfrag-ethernet-" + bytes([0xAA]) * 16
    r1 = frame(ts=1_000_000, link=1, payload=p1)
    r2 = frame(ts=2_000_000, link=1, pflags=0x0004,
               payload=vlan_payload(0x88A8, 2048, b"vlan-frame-payload-xyz"))
    r3 = frame(ts=3_000_000, link=101, payload=b"rawip-packet-data")
    b1 = pcx_block(r1 + r2 + r3, pkt_count=3)

    p4 = b"sll-frame-" * 8
    r4 = frame(ts=4_000_000, link=113, payload=p4)
    d1a = b"F1" * 20  # 40 bytes, aligned
    d1b = b"F2" * 12  # 24 bytes, aligned
    d1c = b"0123456789abc"  # 13 bytes final
    r5 = frag_frame(0, d1a, more=1, flow=1, ts=5_000_000)
    r6 = frag_frame(40, d1b, more=1, flow=1, ts=6_000_000)
    r7 = frag_frame(64, d1c, more=0, flow=1, ts=7_000_000)
    recs2 = r4 + r5 + r6 + r7
    comp2, uncomp2 = lz_compress_data(recs2)
    assert uncomp2 == recs2
    b2 = pcx_block(recs2, codec=1, comp=comp2, pkt_count=4)

    a2 = b"A" * 16
    e2 = b"E" * 16
    last2 = b"LAST007"  # 7 bytes
    r8 = frag_frame(16, e2, more=1, flow=2, ts=8_000_000)
    r9 = frag_frame(0, a2, more=1, flow=2, ts=9_000_000)
    r10 = frag_frame(32, last2, more=0, flow=2, ts=10_000_000)
    p11 = b"after-frags"
    r11 = frame(ts=11_000_000, link=1, payload=p11)
    r12 = frag_frame(0, b"reuse-flow-id", more=0, flow=1, ts=12_000_000)
    b3 = pcx_block(r8 + r9 + r10 + r11 + r12, pkt_count=5)

    data = h + b1 + b2 + b3

    # Independent Python reference for the expected result.
    hsh = FNV_OFF
    hsh = fnv_packet(hsh, 1, p1)
    hsh = fnv_packet(hsh, 1, vlan_payload(0x88A8, 2048, b"vlan-frame-payload-xyz"))
    hsh = fnv_packet(hsh, 101, b"rawip-packet-data")
    hsh = fnv_packet(hsh, 113, p4)
    asm1 = d1a + d1b + d1c
    hsh = fnv_update(hsh, asm1)
    asm2 = a2 + e2 + last2
    hsh = fnv_update(hsh, asm2)
    hsh = fnv_packet(hsh, 1, p11)
    hsh = fnv_update(hsh, b"reuse-flow-id")

    total_bytes = (len(p1) + len(vlan_payload(0x88A8, 2048,
                                             b"vlan-frame-payload-xyz"))
                   + len(b"rawip-packet-data") + len(p4) + len(p11)
                   + len(asm1) + len(asm2) + len(b"reuse-flow-id"))
    expected = {"ok": True, "blocks": 3, "packets": 8,
                "reassembled": 3, "total_bytes": total_bytes,
                "digest": "%016x" % hsh}
    return data, expected


# ---------------------------------------------------------------- runner

def run_bin(binpath, path):
    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=0:print_legend=0"
    env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=0"
    r = subprocess.run([str(binpath), "decode", str(path)],
                        capture_output=True, timeout=120, env=env)
    return r.returncode, r.stdout.decode("utf-8", "replace"), \
        r.stderr.decode("utf-8", "replace")


class TestVerify(unittest.TestCase):
    def test_case_count_at_least_60(self):
        self.assertGreaterEqual(len(CASES), 60,
                                "need at least 60 malformed/valid cases")

    def test_all_cases_release_and_asan(self):
        self.assertTrue(RELEASE.exists(), "build release binary first: make all")
        asan_ok = ASAN.exists()
        failures = []
        code_seen = set()
        for name, data, expected in CASES:
            path = Path(__file__).resolve().parent.parent / ".tmp" / (name + ".pcx")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            try:
                rc, out, err = run_bin(RELEASE, path)
                if rc < 0:
                    failures.append(f"{name}: release killed by signal {-rc}\n{err[:1500]}")
                    continue
                try:
                    d = json.loads(out)
                except Exception:
                    failures.append(f"{name}: release bad JSON {out[:300]!r} {err[:800]!r}")
                    continue
                if expected == "OK":
                    if rc != 0 or not d.get("ok"):
                        failures.append(f"{name}: release expected OK rc={rc} d={d} err={err[:800]}")
                else:
                    code_seen.add(expected)
                    if rc != 1 or d.get("ok") is not False or d.get("error") != expected:
                        failures.append(
                            f"{name}: release expected {expected} rc={rc} d={d} err={err[:800]}")
                if asan_ok:
                    rc2, out2, err2 = run_bin(ASAN, path)
                    if rc2 < 0:
                        failures.append(f"{name}: asan killed by signal {-rc2}\n{err2[:3000]}")
                        continue
                    for m in SAN_MARKERS:
                        if m in err2:
                            failures.append(f"{name}: asan marker {m}: {err2[:3000]}")
                            break
                    try:
                        d2 = json.loads(out2)
                    except Exception:
                        failures.append(f"{name}: asan bad JSON {out2[:300]!r} {err2[:1500]!r}")
                        continue
                    if expected == "OK":
                        if rc2 != 0 or not d2.get("ok"):
                            failures.append(f"{name}: asan expected OK rc={rc2} d={d2}")
                    elif d2.get("error") != expected or rc2 != 1:
                        failures.append(
                            f"{name}: asan expected {expected} rc={rc2} d={d2} err={err2[:800]}")
            except subprocess.TimeoutExpired:
                failures.append(f"{name}: timeout")
        print(f"\n[verify] ran {len(CASES)} cases; error codes covered: "
              f"{sorted(code_seen)}")
        if failures:
            self.fail("\n\n".join(failures))

    def test_golden_multi_block_fragmentation(self):
        data, expected = build_golden()
        path = ROOT / ".tmp" / "golden.pcx"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rc, out, err = run_bin(RELEASE, path)
        self.assertEqual(rc, 0, f"release golden failed: {out} {err}")
        d = json.loads(out)
        for k, v in expected.items():
            self.assertEqual(d.get(k), v, f"field {k}: {d.get(k)!r} != {v!r}\nfull={d}")
        if ASAN.exists():
            rc2, out2, err2 = run_bin(ASAN, path)
            self.assertEqual(rc2, 0, f"asan golden failed: {out2} {err2}")
            for m in SAN_MARKERS:
                self.assertNotIn(m, err2, f"sanitizer report: {err2[:3000]}")
            d2 = json.loads(out2)
            self.assertEqual(d2, d, f"asan/release mismatch: {d2} vs {d}")

    def test_missing_file_io_error(self):
        for binp in (RELEASE, ASAN):
            if not binp.exists():
                continue
            rc, out, err = run_bin(binp, ROOT / ".tmp" / "does_not_exist.pcx")
            self.assertEqual(rc, 1, err)
            d = json.loads(out)
            self.assertEqual(d, {"ok": False, "error": "IO_ERROR"})
            if binp == ASAN:
                for m in SAN_MARKERS:
                    self.assertNotIn(m, err)

    def test_cli_usage(self):
        r = subprocess.run([str(RELEASE)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage", r.stderr)

    def test_max_block_count_scale(self):
        data = (pcx_header(block_count=4096, max_flows=1) + b"".join(
            pcx_block(frame(ts=1000 + i, link=1, payload=b"x"), pkt_count=1)
            for i in range(4096)))
        p = ROOT / ".tmp" / "maxblocks.pcx"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        rc, out, err = run_bin(RELEASE, p)
        self.assertEqual(rc, 0, f"{out} {err}")
        d = json.loads(out)
        self.assertTrue(d["ok"])
        self.assertEqual(d["blocks"], 4096)
        self.assertEqual(d["packets"], 4096)
        self.assertEqual(d["total_bytes"], 4096)
        if ASAN.exists():
            rc2, out2, err2 = run_bin(ASAN, p)
            self.assertEqual(rc2, 0, err2[:2000])
            for m in SAN_MARKERS:
                self.assertNotIn(m, err2)

    def test_random_mutation_fuzz_asan(self):
        if not ASAN.exists():
            self.skipTest("netpcap_asan not built")
        data, _ = build_golden()
        rng = random.Random(20261209)
        fuzz_dir = ROOT / ".tmp" / "fuzz"
        fuzz_dir.mkdir(parents=True, exist_ok=True)
        failures = []
        for i in range(160):
            b = bytearray(data)
            op = rng.randrange(5)
            if op == 0 and b:  # flip byte
                b[rng.randrange(len(b))] ^= 1 << rng.randrange(8)
            elif op == 1:  # insert byte
                pos = rng.randrange(len(b) + 1)
                b.insert(pos, rng.randrange(256))
            elif op == 2 and b:  # delete
                del b[rng.randrange(len(b))]
            elif op == 3 and b:  # truncate
                del b[rng.randrange(len(b)):]
            else:  # overwrite u32 at random aligned-ish spot
                pos = rng.randrange(max(1, len(b) - 4))
                b[pos:pos + 4] = struct.pack("<I", rng.randrange(1 << 32))
            p = fuzz_dir / f"fuzz_{i}.pcx"
            p.write_bytes(bytes(b))
            try:
                rc, out, err = run_bin(ASAN, p)
            except subprocess.TimeoutExpired:
                failures.append(f"fuzz {i}: timeout")
                continue
            if rc < 0:
                failures.append(f"fuzz {i}: signal {-rc}\n{err[:3000]}")
                continue
            for m in SAN_MARKERS:
                if m in err:
                    failures.append(f"fuzz {i}: sanitizer {m}\n{err[:3000]}")
                    break
            else:
                try:
                    d = json.loads(out)
                    self.assertIn("ok", d)
                    if rc == 1:
                        self.assertFalse(d["ok"])
                        self.assertIn("error", d)
                    elif rc == 0:
                        self.assertTrue(d["ok"])
                except Exception as e:
                    failures.append(f"fuzz {i}: bad output {out[:200]!r} {err[:1000]!r}: {e}")
        if failures:
            self.fail("\n\n".join(failures[:20]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

