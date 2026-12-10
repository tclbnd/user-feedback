#!/usr/bin/env python3
"""ASan/UBSan verification for N286 (bwtblock)."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bwtblock_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        raw = td / "mix.bin"
        arc = td / "mix.bwtz"
        dec = td / "mix.dec"
        payload = b"A" * 12000 + b"ABAB" * 3000 + bytes((i * 131 + 17) & 0xFF for i in range(4096))
        raw.write_bytes(payload)

        r1 = subprocess.run([str(BIN), "compress", str(raw), str(arc), "4096"], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        r2 = subprocess.run([str(BIN), "decompress", str(arc), str(dec)], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)
        assert dec.read_bytes() == payload

        # Truncated archive under ASan
        trunc = td / "trunc.bwtz"
        trunc.write_bytes(arc.read_bytes()[:-5])
        r3 = subprocess.run([str(BIN), "verify", str(trunc)], capture_output=True, text=True, timeout=20)
        assert r3.returncode == 1 and "Sanitizer" not in r3.stderr, (r3.returncode, r3.stderr)

    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=90)
    assert rb.returncode == 0 and "Sanitizer" not in rb.stderr, (rb.returncode, rb.stderr)
    bo = json.loads(rb.stdout.strip().splitlines()[-1])
    assert bo["ok"] is True and bo["exact_match"] is True
    print("test_asan ok")


if __name__ == "__main__":
    main()
