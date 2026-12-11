#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "cborsec_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        # Deep 500-nested array + billion-length OOM bomb under ASan/UBSan
        p_deep = Path(td) / "deep.cbor"
        p_deep.write_bytes(bytes([0x81] * 500 + [0x00]))
        r1 = subprocess.run([str(BIN), "decode", str(p_deep)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r1.returncode == 1 and json.loads(r1.stdout)["error"] == "DEPTH_LIMIT", r1.stdout + r1.stderr
        assert "AddressSanitizer" not in r1.stderr and "runtime error:" not in r1.stderr, r1.stderr

        p_bomb = Path(td) / "bomb.cbor"
        p_bomb.write_bytes(bytes([0x9A, 0x7F, 0xFF, 0xFF, 0xFF, 0x00]))
        r2 = subprocess.run([str(BIN), "decode", str(p_bomb)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r2.returncode == 1 and json.loads(r2.stdout)["error"] == "INVALID", r2.stdout + r2.stderr
        assert "AddressSanitizer" not in r2.stderr and "runtime error:" not in r2.stderr, r2.stderr
    print("asan tests passed")


if __name__ == "__main__":
    main()
