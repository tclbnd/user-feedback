#!/usr/bin/env python3
"""ASan + UBSan check for ebpfver."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "ebpfver_asan"


def main():
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"rc={r.returncode}\nout={r.stdout}\nerr={r.stderr}"
    assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
    data = json.loads(r.stdout.strip().splitlines()[-1])
    assert data["ok"] is True and data["accepted"] == 25 and data["rejected"] == 15, data
    print("asan tests passed")


if __name__ == "__main__":
    main()
