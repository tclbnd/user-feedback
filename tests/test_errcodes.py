#!/usr/bin/env python3
"""Every documented error code must be reachable; CLI misuse must fail cleanly."""
import json
import os
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TD = tempfile.mkdtemp(prefix="colframe_err_")
BIN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "colframe")
seen = set()
failures = []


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


def hdr(pl, ncols=1, nrows=10, flags=0, version=1, hint=0):
    return b"CFR1" + bytes([version, flags]) + struct.pack("<HIII", ncols, nrows, hint, pl)


def ch(t, c, hn, bl):
    return bytes([t, c, hn]) + struct.pack("<I", bl)


def case(name, data, expect):
    path = os.path.join(TD, name + ".bin")
    with open(path, "wb") as f:
        f.write(data)
    r = subprocess.run([BIN, "decode", path], capture_output=True)
    try:
        code = json.loads(r.stdout.decode())["error"]
    except Exception:
        failures.append((name, "no error JSON", r.stdout, r.stderr))
        return
    seen.add(code)
    if code != expect:
        failures.append((name, f"want {expect} got {code}"))
    if r.returncode != 1:
        failures.append((name, f"rc={r.returncode}"))


case("bad_magic", b"XXXX" + b"\0" * 20, "BAD_MAGIC")
case("bad_version", hdr(0, version=9), "BAD_VERSION")
case("bad_flags", hdr(0, flags=0x80), "BAD_FLAGS")
case("bad_crc", hdr(0, flags=1) + b"\0\0\0\0", "BAD_CRC")
case("truncated", hdr(50) + b"\0" * 5, "TRUNCATED")
case("trailing", hdr(0) + b"Z", "TRAILING_BYTES")
case("bad_limit_cols", hdr(0, ncols=0), "BAD_LIMIT")
case("bad_limit_rows", hdr(0, nrows=99999999), "BAD_LIMIT")
case("bad_limit_hint", hdr(0, hint=99999999), "BAD_LIMIT")
case("bad_codec_type", hdr(7) + ch(7, 0, 0, 0), "BAD_CODEC")
case("bad_codec_int", hdr(7) + ch(0, 9, 0, 0), "BAD_CODEC")
case("bad_bitmap_flag", hdr(7) + ch(0, 0, 5, 0), "BAD_BITMAP")
# bitmap padding bits set: nrows=10 -> 2 bytes, last must have top 6 bits zero
bm_bad = bytes([0xFF, 0x04])
body = bm_bad + b"\0" * 80
case("bad_bitmap_pad", hdr(7 + len(body)) + ch(0, 0, 1, len(body)) + body, "BAD_BITMAP")
# varint never terminates: block sized to exactly contain the 0x80 run
vv = b"\x0c" + b"\0" * 8 + b"\x80" * 10
case("bad_varint", hdr(7 + len(vv)) + ch(0, 1, 0, len(vv)) + vv, "BAD_VARINT")
# dict bit width too large
body = uleb(1) + uleb(1) + b"x" + b"\x11"
case("bad_bitwidth", hdr(7 + len(body), nrows=1) + ch(1, 3, 0, len(body)) + body, "BAD_BITWIDTH")
# dict index out of range
body = uleb(1) + uleb(1) + b"x" + b"\x01" + uleb(1 << 1) + b"\x01"
case("bad_dict_index", hdr(7 + len(body), nrows=1) + ch(1, 3, 0, len(body)) + body, "BAD_DICT_INDEX")
# invalid utf-8
body = uleb(1) + uleb(1) + b"\xff" + b"\x00"
case("bad_utf8", hdr(7 + len(body), nrows=1) + ch(1, 3, 0, len(body)) + body, "BAD_UTF8")
# invalid segment header: hdr=0 means count/groups=0, which the spec forbids
bp = b"\x0c" + struct.pack("<q", 0) + b"\x00"
case("bad_stream", hdr(7 + len(bp)) + ch(0, 1, 0, len(bp)) + bp, "BAD_STREAM")

# BAD_ARGS: missing file and malformed CLI
r = subprocess.run([BIN, "decode", os.path.join(TD, "does_not_exist.bin")], capture_output=True)
if json.loads(r.stdout.decode()).get("error") != "BAD_ARGS":
    failures.append(("missing_file", r.stdout))
r = subprocess.run([BIN], capture_output=True)
if r.returncode != 1 or json.loads(r.stdout.decode()).get("error") != "BAD_ARGS":
    failures.append(("no_args", r.stdout, r.returncode))
seen.add("BAD_ARGS")

required = {"BAD_ARGS", "BAD_MAGIC", "BAD_VERSION", "BAD_FLAGS", "BAD_CRC", "TRUNCATED",
            "TRAILING_BYTES", "BAD_LIMIT", "BAD_CODEC", "BAD_BITMAP", "BAD_VARINT",
            "BAD_BITWIDTH", "BAD_DICT_INDEX", "BAD_UTF8", "BAD_STREAM"}
missing = required - seen
if missing:
    failures.append(("coverage", f"not exercised: {sorted(missing)}"))

if failures:
    print("FAILURES:")
    for f in failures:
        print(" ", f)
    sys.exit(1)
print(f"ALL {len(seen)} ERROR CODES COVERED")
