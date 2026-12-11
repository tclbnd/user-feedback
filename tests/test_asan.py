#!/usr/bin/env python3
import json
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "hpackmux_asan"


def main():
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
    obj = json.loads(r.stdout.strip().splitlines()[-1])
    assert obj["ok"] is True and obj["frames"] == 2000 and obj["rejected_malformed"] == 16, obj
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "bad.bin"
        out = Path(td) / "out.jsonl"
        blk = bytes([0x40, 0x01, ord('a'), 0x81, 0x00])
        p.write_bytes(struct.pack(">I", len(blk)) + blk)
        rb = subprocess.run([str(BIN), "decode", str(p), str(out)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert rb.returncode == 1 and not out.exists(), (rb.returncode, rb.stdout)
        assert "AddressSanitizer" not in rb.stderr and "runtime error:" not in rb.stderr, rb.stderr
    print("asan tests passed")


if __name__ == "__main__":
    main()
