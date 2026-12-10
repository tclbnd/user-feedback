#!/usr/bin/env python3
"""ASan/UBSan smoke tests for colscan."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "colscan_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        tsv = td / "a.tsv"
        rows = ["k:INT\ts:STR\tv:INT"]
        nil = "\\N"
        for i in range(500):
            v = nil if i % 7 == 0 else str(i - 250)
            rows.append(f"{i * 3}\tgrp_{i % 5}\t{v}")
        tsv.write_text("\n".join(rows) + "\n", encoding="ascii")
        cb = td / "a.colbin"
        r = subprocess.run([str(BIN), "encode", str(tsv), str(cb)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and "Sanitizer" not in r.stderr, r.stderr
        r2 = subprocess.run([str(BIN), "decode", str(cb)], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr, r2.stderr
        # Corrupt one byte and ensure clean rejection without ASan error
        raw = bytearray(cb.read_bytes())
        raw[len(raw) // 2] ^= 0x55
        bad = td / "bad.colbin"
        bad.write_bytes(raw)
        r3 = subprocess.run([str(BIN), "decode", str(bad)], capture_output=True, text=True, timeout=30)
        assert r3.returncode == 1 and "Sanitizer" not in r3.stderr, (r3.returncode, r3.stderr)
    print("test_asan: OK")


if __name__ == "__main__":
    main()
