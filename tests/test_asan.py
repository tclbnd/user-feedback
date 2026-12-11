#!/usr/bin/env python3
"""ASan/UBSan smoke tests for polybool."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "polybool_asan"


def main():
    lines = [
        "POLY A 2",
        "RING 4", "0 0", "20 0", "20 20", "0 20",
        "RING 4", "5 5", "15 5", "15 15", "5 15",
        "POLY B 1",
        "RING 3", "2 2", "18 7", "7 18",
        "OP UNION", "OP INTERSECT", "OP DIFF", "OP XOR",
        "QUERY 10 10", "QUERY 2 2",
    ]
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "Sanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert len(outs) == 6
    print("test_asan: OK")


if __name__ == "__main__":
    main()
