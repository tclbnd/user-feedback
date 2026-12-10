#!/usr/bin/env python3
"""ASan + UBSan check for deflatez."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "deflatez_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        raw_p = Path(td) / "in.bin"
        dfz = Path(td) / "a.dfz"
        out = Path(td) / "a.out"
        payload = (b"XYZ" * 10000) + bytes((i * 37) & 0xFF for i in range(5000))
        raw_p.write_bytes(payload)
        r1 = subprocess.run([str(BIN), "compress", str(raw_p), str(dfz), "dynamic"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        r2 = subprocess.run([str(BIN), "decompress", str(dfz), str(out), "1"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr and out.read_bytes() == payload, (r2.returncode, r2.stderr)

        # Malformed truncated & bit-flipped inputs under ASan
        blob = bytearray(dfz.read_bytes())
        for idx, mutated in enumerate([blob[:10], blob[:-1], b"DFZ1\x07\x00\x00\x00\x00\x00\x00\x00\x00"]):
            bp = Path(td) / f"bad_{idx}.dfz"
            bp.write_bytes(bytes(mutated))
            rb = subprocess.run([str(BIN), "decompress", str(bp), str(out), "1"], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
            assert rb.returncode == 1 and "Sanitizer" not in rb.stderr, (idx, rb.returncode, rb.stderr)
    print("asan tests passed")


if __name__ == "__main__":
    main()
