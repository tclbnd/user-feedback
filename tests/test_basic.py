#!/usr/bin/env python3
"""Basic test suite for deflatez."""
import json
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "deflatez"


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    assert r.returncode == expect_rc, f"{args}: rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_modes_chunking_and_zlib_interop():
    with tempfile.TemporaryDirectory() as td:
        raw_p = Path(td) / "in.bin"
        payload = (b"hello deflatez overlap AAAAAAAAAAAAAAAA! " * 300) + bytes(range(256)) * 4
        raw_p.write_bytes(payload)
        for mode in ("dynamic", "fixed", "stored"):
            dfz = Path(td) / f"{mode}.dfz"
            out = Path(td) / f"{mode}.out"
            c = run_bin(["compress", str(raw_p), str(dfz), mode])
            assert c["ok"] is True and c["raw_bytes"] == len(payload), c
            # Verify raw RFC 1951 payload interoperates with standard zlib!
            blob = dfz.read_bytes()
            assert blob[:4] == b"DFZ1"
            assert zlib.decompress(blob[4:-8], -15) == payload
            d = run_bin(["decompress", str(dfz), str(out), "1,3,11,29"])
            assert d["ok"] is True and d["crc32"] == c["crc32"] and out.read_bytes() == payload, d


if __name__ == "__main__":
    test_modes_chunking_and_zlib_interop()
    print("basic tests passed")
