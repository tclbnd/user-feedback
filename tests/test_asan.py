#!/usr/bin/env python3
"""ASan/UBSan verification for N285 (quiccong)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "quiccong_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "trace.txt"
        p.write_text(
            "CONFIG 1200 10 25 100\n"
            "SEND 0 0 1200 1\n"
            "SEND 5 1 1200 1\n"
            "SEND 10 2 1200 1\n"
            "SEND 15 3 1200 1\n"
            "SEND 20 4 1200 1\n"
            "SEND 25 5 1200 1\n"
            "ACK 60 5 10 1 0 1\n"
            "TICK 600\n"
            "STAT 600\n",
            encoding="utf-8",
        )
        r1 = subprocess.run([str(BIN), "sim", str(p)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        o1 = json.loads(r1.stdout.strip().splitlines()[-1])
        assert o1["ok"] is True

        bad = Path(td) / "bad.txt"
        bad.write_text("SEND 0 2 1200 1\nACK 10 2 0 5\n", encoding="utf-8")
        r2 = subprocess.run([str(BIN), "sim", str(bad)], capture_output=True, text=True, timeout=20)
        assert r2.returncode == 1 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)

    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=60)
    assert rb.returncode == 0 and "Sanitizer" not in rb.stderr, (rb.returncode, rb.stderr)
    bo = json.loads(rb.stdout.strip().splitlines()[-1])
    assert bo["ok"] is True and bo["packets"] == 200000
    print("test_asan ok")


if __name__ == "__main__":
    main()
