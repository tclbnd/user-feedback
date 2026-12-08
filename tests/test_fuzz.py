#!/usr/bin/env python3
"""Exhaustive malformed-frame fuzzing for colframe.

Every input must produce either:
  * rc == 1 with stdout {"error":"CODE"}  (rejected), or
  * rc == 0 with the summary JSON         (accepted valid frame).
A signal crash, non-JSON output, or sanitizer report means failure.
"""
import json
import os
import random
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TD = tempfile.mkdtemp(prefix="colframe_fuzz_")
BIN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "colframe")
VALID_CODES = {
    "BAD_ARGS", "BAD_MAGIC", "BAD_VERSION", "BAD_FLAGS", "BAD_CRC",
    "TRUNCATED", "TRAILING_BYTES", "BAD_LIMIT", "BAD_CODEC", "BAD_BITMAP",
    "BAD_VARINT", "BAD_BITWIDTH", "BAD_DICT_INDEX", "BAD_UTF8", "BAD_STREAM",
}

failures = []
case_no = 0


def header(payload_len, ncols=1, nrows=10, flags=0, version=1, hint=0, magic=b"CFR1"):
    return magic + bytes([version, flags]) + struct.pack("<HIII", ncols, nrows, hint, payload_len)


def colhdr(ctype, codec, has_nulls, block_len):
    return bytes([ctype, codec, has_nulls]) + struct.pack("<I", block_len)


def uleb(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def run_case(name, data, expect_error=None):
    global case_no
    case_no += 1
    path = os.path.join(TD, f"case_{case_no}_{name}.bin")
    with open(path, "wb") as f:
        f.write(data)
    r = subprocess.run([BIN, "decode", path], capture_output=True)
    if r.returncode < 0:
        failures.append((name, f"killed by signal {-r.returncode}", r.stderr[:200]))
        return False
    try:
        out = json.loads(r.stdout.decode())
    except Exception:
        failures.append((name, f"non-JSON stdout rc={r.returncode}", r.stdout[:120], r.stderr[:120]))
        return False
    if "error" in out:
        if r.returncode != 1:
            failures.append((name, f"error but rc={r.returncode}", out))
            return False
        if out["error"] not in VALID_CODES:
            failures.append((name, f"unknown code {out['error']}", out))
            return False
        if expect_error and out["error"] != expect_error:
            failures.append((name, f"expected {expect_error} got {out['error']}", out))
            return False
        return False  # rejected (normal)
    if r.returncode != 0:
        failures.append((name, f"summary but rc={r.returncode}", out))
        return False
    return True  # accepted


# ---------------------------------------------------------------- hand-built
def hand_cases():
    accepted = 0
    # 1. empty / tiny inputs
    for n in range(0, 25):
        if run_case(f"zeros_{n}", b"\x00" * n):
            failures.append((f"zeros_{n}", "accepted", b""))
    run_case("short_magic", b"CFR")
    run_case("magic_only", b"CFR1")
    run_case("hdr_19", b"CFR1" + b"\x01\x00" + b"\x00" * 13)

    # 2. bad version / flags
    run_case("bad_version", header(0, version=7))
    run_case("flag_bit7", header(0, flags=0x80))
    run_case("flag_bits", header(0, flags=0x02))
    run_case("flag_both", header(4, flags=0x03))

    # 3. bad limits in header
    run_case("zero_cols", header(0, ncols=0))
    run_case("too_many_cols", header(0, ncols=65))
    run_case("huge_rows", header(0, nrows=2000001))
    run_case("max_rows_empty", header(0, nrows=2000000))
    run_case("hint_big", header(0, hint=67108865))
    run_case("payload_huge", header(0xFFFFFFFF))

    # 4. length mismatches
    run_case("trunc_payload", header(100) + b"\x00" * 10)
    run_case("trailing_payload", header(0) + b"X")
    run_case("crc_trunc", header(0, flags=1) + b"\x00\x00")
    run_case("crc_bad", header(0, flags=1) + b"\x00\x00\x00\x00", expect_error="BAD_CRC")

    # 5. column header truncation / bad types
    run_case("colhdr_trunc", header(7) + b"\x00\x00")
    run_case("bad_ctype", header(7) + colhdr(9, 0, 0, 0))
    run_case("bad_codec_int", header(7) + colhdr(0, 4, 0, 0))
    run_case("bad_codec_str", header(7) + colhdr(1, 0, 0, 0))
    run_case("bad_hasnull", header(7) + colhdr(0, 0, 2, 0))
    run_case("block_overrun", header(7) + colhdr(0, 0, 0, 100))

    # 6. bitmap problems
    # has_nulls=1, nrows=10 -> 2 bitmap bytes needed but block is 0 len
    run_case("bitmap_missing", header(7) + colhdr(0, 0, 1, 0))
    good_bm = bytes([0xFF, 0x03])  # 10 rows all non-null, padding clean
    body = good_bm + b"\x00" * 80
    if run_case("plain_nulls_ok", header(7 + len(body)) + colhdr(0, 0, 1, len(body)) + body):
        accepted += 1
    bad_bm = bytes([0xFF, 0x04])  # padding bit set
    body = bad_bm + b"\x00" * 80
    run_case("bitmap_padding", header(7 + len(body)) + colhdr(0, 0, 1, len(body)) + body,
             expect_error="BAD_BITMAP")

    # 7. plain int truncation
    body = good_bm + b"\x00" * 70  # claims 10 nn values (80 bytes) but short
    run_case("plain_short", header(7 + len(body)) + colhdr(0, 0, 1, len(body)) + body,
             expect_error="TRUNCATED")

    # 8. RLE/BP integer stream malformations
    rle_base = b"\x0c" + struct.pack("<q", 500)          # bw=12, base=500
    # varint runs past EOF
    run_case("rle_varint_eof", header(7 + len(rle_base) + 2) +
             colhdr(0, 1, 0, len(rle_base) + 2) + rle_base + b"\x80\x80")
    # RLE count exceeds nn
    seg = uleb(200 << 1) + b"\x00\x00"
    run_case("rle_count_big", header(7 + len(rle_base) + len(seg)) +
             colhdr(0, 1, 0, len(rle_base) + len(seg)) + rle_base + seg,
             expect_error="BAD_STREAM")
    # RLE value wider than bw (high bits set); frame ends right after, both
    # TRUNCATED (data exhausted) and BAD_STREAM (mask violation) are valid.
    seg = uleb(1 << 1) + b"\xff\x0f"
    run_case("rle_highbits", header(7 + len(rle_base) + len(seg)) +
             colhdr(0, 1, 0, len(rle_base) + len(seg)) + rle_base + seg)
    # bit-packed groups overrun block
    seg = uleb((4 << 1) | 1)
    run_case("bp_overrun", header(7 + len(rle_base) + len(seg)) +
             colhdr(0, 1, 0, len(rle_base) + len(seg)) + rle_base + seg,
             expect_error="TRUNCATED")
    # bad bit widths
    run_case("bw_65", header(7 + 9) + colhdr(0, 1, 0, 9) + b"\x41" + b"\x00" * 8,
             expect_error="BAD_BITWIDTH")
    # segment header zero (cnt/groups = 0)
    seg = b"\x00"
    run_case("seg_zero", header(7 + len(rle_base) + 1) +
             colhdr(0, 1, 0, len(rle_base) + 1) + rle_base + seg,
             expect_error="BAD_STREAM")
    # 11-byte overlong varint
    run_case("varint_long", header(7 + len(rle_base) + 11) +
             colhdr(0, 1, 0, len(rle_base) + 11) + rle_base + b"\x80" * 10 + b"\x00",
             expect_error="BAD_VARINT")
    # 10th byte with too many bits
    run_case("varint_10th", header(7 + len(rle_base) + 10) +
             colhdr(0, 1, 0, len(rle_base) + 10) + rle_base + b"\x80" * 9 + b"\x02",
             expect_error="BAD_VARINT")

    # 9. delta-zigzag truncation
    run_case("delta_eof", header(8) + colhdr(0, 2, 0, 8) + b"\x80\x80")

    # 10. dictionary malformations
    # huge dict size (varint itself truncated inside block -> TRUNCATED)
    run_case("dict_huge", header(7 + 5) + colhdr(1, 3, 0, 5) + uleb(70000))
    # huge dict size fully contained -> BAD_LIMIT
    dv = uleb(70000)
    run_case("dict_huge2", header(7 + len(dv) + 16) +
             colhdr(1, 3, 0, len(dv) + 16) + dv + b"\x00" * 16,
             expect_error="BAD_LIMIT")
    # dict entry length overruns block
    body = uleb(1) + uleb(50)
    run_case("dict_entry_eof", header(7 + len(body)) + colhdr(1, 3, 0, len(body)) + body,
             expect_error="TRUNCATED")
    # invalid UTF-8 (0xFF)
    body = uleb(1) + uleb(1) + b"\xff" + b"\x00"   # bw=0 after entry
    run_case("dict_utf8", header(7 + len(body)) + colhdr(1, 3, 0, len(body)) + body,
             expect_error="BAD_UTF8")
    # valid 1-entry dict, bw=0, one RLE index
    body = uleb(1) + uleb(1) + b"a" + b"\x00" + uleb(1 << 1)
    if run_case("dict_ok", header(7 + len(body), nrows=1) +
                colhdr(1, 3, 0, len(body)) + body):
        accepted += 1
    # index out of range: dsz=1, bw=1 RLE value 1
    body = uleb(1) + uleb(1) + b"a" + b"\x01" + uleb(1 << 1) + b"\x01"
    run_case("dict_idx_bad", header(7 + len(body), nrows=1) +
             colhdr(1, 3, 0, len(body)) + body,
             expect_error="BAD_DICT_INDEX")
    # bw > 16
    body = uleb(1) + uleb(1) + b"a" + b"\x11"
    run_case("dict_bw", header(7 + len(body), nrows=1) +
             colhdr(1, 3, 0, len(body)) + body,
             expect_error="BAD_BITWIDTH")
    # zero dict but rows present
    body = uleb(0) + b"\x00" + uleb(1 << 1)
    run_case("dict_empty", header(7 + len(body), nrows=1) +
             colhdr(1, 3, 0, len(body)) + body,
             expect_error="BAD_STREAM")

    # 11. second block header missing while payload still claims bytes
    one = colhdr(0, 2, 0, 1) + b"\x00"
    run_case("two_blocks_one_hdr", header(7 + len(one) + 3, ncols=1) + one + b"\x00\x00\x00")

    # 12. valid zero-row frame (all codecs)
    for ctype, codec in [(0, 0), (0, 1), (0, 2), (1, 3)]:
        if codec == 1:
            body = b"\x00" + b"\x00" * 8
        elif codec == 2:
            body = b""
        elif codec == 3:
            body = uleb(0) + b"\x00"
        else:
            body = b""
        if run_case(f"zerorow_{codec}", header(7 + len(body), nrows=0) +
                    colhdr(ctype, codec, 0, len(body)) + body):
            accepted += 1
    return accepted


# ---------------------------------------------------------------- random mutation
def mutate(data, rng):
    data = bytearray(data)
    if not data:
        return bytes(data)
    mode = rng.randrange(6)
    if mode == 0 and len(data) > 1:                       # truncate
        del data[rng.randrange(len(data)):]
    elif mode == 1:                                       # insert junk
        data.insert(rng.randrange(len(data) + 1), rng.randrange(256))
    elif mode == 2:                                       # flip byte
        data[rng.randrange(len(data))] = rng.randrange(256)
    elif mode == 3:                                       # append junk
        data += bytes(rng.randrange(32) for _ in range(rng.randrange(1, 20)))
    elif mode == 4 and len(data) >= 4:                    # mess header fields
        off = rng.randrange(4, min(20, len(data)))
        data[off] = rng.randrange(256)
    else:                                                 # repeated stretch
        pos = rng.randrange(len(data))
        data[pos:pos] = data[pos:pos + rng.randrange(1, 8)]
    return bytes(data)


def random_cases(seeds, rounds=400):
    rng = random.Random(20261209)
    accepted = 0
    for seed in seeds:
        for _ in range(rounds):
            data = mutate(seed, rng)
            if run_case("rand", data):
                accepted += 1
    return accepted


def main():
    accepted_h = hand_cases()
    # seeds: valid-ish frames covering every codec plus the crash_demo shapes
    seeds = []
    seeds.append(header(0))
    body = b"\x00" * 80
    seeds.append(header(7 + len(body)) + colhdr(0, 0, 0, len(body)) + body)
    rle = b"\x0c" + struct.pack("<q", 7) + uleb(10 << 1) + b"\x01\x00"
    seeds.append(header(7 + len(rle)) + colhdr(0, 1, 0, len(rle)) + rle)
    bp = b"\x03" + struct.pack("<q", 0) + uleb((1 << 1) | 1) + b"\x00\x00\x00"
    seeds.append(header(7 + len(bp)) + colhdr(0, 1, 0, len(bp)) + bp)
    delta = b"".join(uleb(v) for v in (0x14, 0x06, 0x02))
    seeds.append(header(7 + len(delta)) + colhdr(0, 2, 0, len(delta)) + delta)
    dic = uleb(2) + uleb(1) + b"x" + uleb(1) + b"y" + b"\x01" + uleb(2 << 1) + b"\x01"
    seeds.append(header(7 + len(dic), nrows=2) + colhdr(1, 3, 0, len(dic)) + dic)
    accepted_r = random_cases(seeds)

    print(f"total cases: {case_no}")
    print(f"accepted (valid) frames: {accepted_h + accepted_r}")
    if failures:
        print(f"FAILURES: {len(failures)}")
        for f in failures[:40]:
            print(" ", f)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
