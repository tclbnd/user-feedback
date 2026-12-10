#!/usr/bin/env python3
"""ASan/UBSan verification for N288 (bddsat)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bddsat_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "a.bdd"
        p.write_text(
            "VARS 6\n"
            "VAR x0 0\nVAR x1 1\nVAR x2 2\nVAR x3 3\n"
            "APPLY f1 XOR x0 x1\n"
            "APPLY f2 AND f1 x2\n"
            "RENAME f3 f2 0:3 2:0 3:2\n"
            "EXISTS e1 f3 0\n"
            "FORALL a1 f3 1\n"
            "DEL f1\nDEL f2\nGC\n"
            "SATCOUNT e1\nSATCOUNT a1\n",
            encoding="utf-8",
        )
        r1 = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)

    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=90)
    assert rb.returncode == 0 and "Sanitizer" not in rb.stderr, (rb.returncode, rb.stderr)
    bo = json.loads(rb.stdout.strip().splitlines()[-1])
    assert bo["ok"] is True and bo["queens10_count"] == "724"
    print("test_asan ok")


if __name__ == "__main__":
    main()
