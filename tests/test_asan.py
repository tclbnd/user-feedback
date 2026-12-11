#!/usr/bin/env python3
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "vlgparse_asan"


def main():
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["ok"] is True and o["cycles"] == 20000 and o["mismatches"] == 0 and o["rules_caught"] == 6, o
    print("asan tests passed")


if __name__ == "__main__":
    main()
