#!/usr/bin/env python3
"""ASan + UBSan test for wasminterp."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "wasminterp_asan"


def main():
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "Sanitizer" not in r.stderr, (r.returncode, r.stderr)
    data = json.loads(r.stdout.strip().splitlines()[-1])
    assert data["ok"] is True and data["exact_verified"] is True and data["instructions"] >= 5000000, data
    print("asan tests passed")


if __name__ == "__main__":
    main()
