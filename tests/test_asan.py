#!/usr/bin/env python3
"""ASan/UBSan verification for N284 (lpdual)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "lpdual_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "beale.lp"
        p.write_text(
            "DIMS 7 3\n"
            "OBJ -0.75 20 -0.5 6 0 0 0\n"
            "CON 0 = 0 0:0.25 1:-8 2:-1 3:9 4:1\n"
            "CON 1 = 0 0:0.5 1:-12 2:-0.5 3:3 5:1\n"
            "CON 2 = 1 2:1 6:1\n",
            encoding="utf-8",
        )
        r1 = subprocess.run([str(BIN), "solve", str(p)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        o1 = json.loads(r1.stdout.strip())
        assert o1["ok"] is True and o1["status"] == "OPTIMAL"

        bad = Path(td) / "bad.lp"
        bad.write_text("DIMS 2 1\nOBJ 1 nan\nCON 0 <= 1 0:1\n", encoding="utf-8")
        r2 = subprocess.run([str(BIN), "solve", str(bad)], capture_output=True, text=True, timeout=20)
        assert r2.returncode == 1 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)

    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=60)
    assert rb.returncode == 0 and "Sanitizer" not in rb.stderr, (rb.returncode, rb.stderr)
    bo = json.loads(rb.stdout.strip().splitlines()[-1])
    assert bo["ok"] is True and bo["verified"] == 120
    print("test_asan ok")


if __name__ == "__main__":
    main()
