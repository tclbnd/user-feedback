#!/usr/bin/env python3
"""Basic test suite for wasminterp."""
import json
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "wasminterp"


def u32(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def i32(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if (v == 0 and (b & 0x40) == 0) or (v == -1 and (b & 0x40) != 0):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def sec(sid, body):
    return bytes([sid]) + u32(len(body)) + body


def build_div_mod_wasm():
    hdr = b"\x00asm\x01\x00\x00\x00"
    # type 0: (i32, i32) -> i32
    t = u32(1) + b"\x60\x02\x7f\x7f\x01\x7f"
    f = u32(1) + u32(0)
    e = u32(1) + u32(4) + b"divs" + b"\x00" + u32(0)
    # body: local.get 0; local.get 1; i32.div_s; end
    body = u32(0) + b"\x20\x00\x20\x01\x6d\x0b"
    c = u32(1) + u32(len(body)) + body
    return hdr + sec(1, t) + sec(3, f) + sec(7, e) + sec(10, c)


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert r.returncode == expect_rc, f"{args}: rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_div_and_traps():
    with tempfile.TemporaryDirectory() as td:
        w = Path(td) / "div.wasm"
        w.write_bytes(build_div_mod_wasm())
        v = run_bin(["validate", str(w)])
        assert v["valid"] is True and v["funcs"] == 1, v
        ok = run_bin(["run", str(w), "divs", "100", "-20", "3"])
        assert ok["ok"] is True and ok["results"] == [-6], ok
        dz = run_bin(["run", str(w), "divs", "100", "10", "0"])
        assert dz["ok"] is False and dz["trap"] == "DIV_BY_ZERO", dz
        ov = run_bin(["run", str(w), "divs", "100", "-2147483648", "-1"])
        assert ov["ok"] is False and ov["trap"] == "INT_OVERFLOW", ov


if __name__ == "__main__":
    test_div_and_traps()
    print("basic tests passed")
