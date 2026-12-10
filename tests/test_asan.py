#!/usr/bin/env python3
"""ASan/UBSan smoke tests for raftsim."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "raftsim_asan"


def main():
    lines = [
        "INIT 5",
        "START_ELECTION 0",
        "STEP 4",
        "PROPOSE 0 k SET 10",
        "PROPOSE 0 k ADD 20",
        "STEP 4",
        "SNAPSHOT 0 2",
        "CRASH 4",
        "PROPOSE 0 k ADD 5",
        "STEP 4",
        "SNAPSHOT 0 3",
        "RECOVER 4",
        "STEP 6",
        "GET 4 k",
        "STATE",
    ]
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "Sanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[-2]["value"] == 35
    print("test_asan: OK")


if __name__ == "__main__":
    main()
