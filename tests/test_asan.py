#!/usr/bin/env python3
"""ASan/UBSan verification for N283 (cssflex)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "cssflex_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "nested.txt"
        p.write_text(
            "VIEWPORT 500 400\n"
            "NODE root - dir=column pad=5,5,5,5 rgap=8\n"
            "NODE row1 root dir=row-reverse wrap=wrap-reverse jc=space-evenly ai=baseline cgap=6 rgap=6\n"
            "NODE c1 row1 basis=150 grow=1 shrink=2 minw=80 maxw=180 ch=30 bl=22\n"
            "NODE c2 row1 basis=200 grow=1 shrink=1 minw=90 maxw=160 ch=45 bl=12 margin=0,4,0,2\n"
            "NODE c3 row1 basis=220 grow=2 shrink=1 minw=120 maxw=100 ch=25 bl=18\n",
            encoding="utf-8",
        )
        r1 = subprocess.run([str(BIN), "layout", str(p)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        obj = json.loads(r1.stdout.strip())
        assert obj["ok"] is True and obj["node_count"] == 5

        bad = Path(td) / "bad.txt"
        bad.write_text("NODE root -\nNODE dup root\nNODE dup root\n", encoding="utf-8")
        r2 = subprocess.run([str(BIN), "layout", str(bad)], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 1 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)

    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=60)
    assert rb.returncode == 0 and "Sanitizer" not in rb.stderr, (rb.returncode, rb.stderr)
    bobj = json.loads(rb.stdout.strip().splitlines()[-1])
    assert bobj["ok"] is True and bobj["nodes"] >= 12000
    print("test_asan ok")


if __name__ == "__main__":
    main()
