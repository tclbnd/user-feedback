#!/usr/bin/env python3
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "tensorgrad_asan"


def main():
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["ok"] is True and o["layers"] == 40 and o["ckpt_mem_ratio"] <= 0.45 and o["max_grad_diff"] <= 1e-10, o
    print("asan tests passed")


if __name__ == "__main__":
    main()
