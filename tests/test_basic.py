#!/usr/bin/env python3
"""Basic functional tests for N286 (bwtblock)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bwtblock"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        # 1. Repetitive + text roundtrip + verify
        raw = td / "in.bin"
        arc = td / "out.bwtz"
        dec = td / "dec.bin"
        data = (b"BANANA_BWT_TEST_0123456789_" * 500) + (b"Z" * 10000)
        raw.write_bytes(data)

        r1 = subprocess.run([str(BIN), "compress", str(raw), str(arc), "8192"], capture_output=True, text=True, timeout=20)
        assert r1.returncode == 0, (r1.returncode, r1.stdout, r1.stderr)
        o1 = json.loads(r1.stdout.strip())
        assert o1["ok"] is True and o1["raw_bytes"] == len(data) and o1["ratio"] > 5.0

        rv = subprocess.run([str(BIN), "verify", str(arc)], capture_output=True, text=True, timeout=20)
        assert rv.returncode == 0
        ov = json.loads(rv.stdout.strip())
        assert ov["ok"] is True and ov["crc32"] == o1["crc32"]

        r2 = subprocess.run([str(BIN), "decompress", str(arc), str(dec)], capture_output=True, text=True, timeout=20)
        assert r2.returncode == 0
        assert dec.read_bytes() == data

        # 2. Empty file roundtrip
        emp = td / "empty.bin"
        emp_arc = td / "empty.bwtz"
        emp_dec = td / "empty.dec"
        emp.write_bytes(b"")
        assert subprocess.run([str(BIN), "compress", str(emp), str(emp_arc)], capture_output=True, text=True).returncode == 0
        assert subprocess.run([str(BIN), "decompress", str(emp_arc), str(emp_dec)], capture_output=True, text=True).returncode == 0
        assert emp_dec.read_bytes() == b""

        # 3. Single-byte bit flip rejected as CORRUPT
        corrupt = bytearray(arc.read_bytes())
        corrupt[-1] ^= 0x01
        bad = td / "bad.bwtz"
        bad.write_bytes(corrupt)
        rb = subprocess.run([str(BIN), "verify", str(bad)], capture_output=True, text=True, timeout=20)
        assert rb.returncode == 1 and json.loads(rb.stdout.strip())["error"] == "CORRUPT"

    print("test_basic ok")


if __name__ == "__main__":
    main()
