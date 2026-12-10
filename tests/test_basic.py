#!/usr/bin/env python3
"""Basic functional tests for N288 (bddsat)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bddsat"


def run_bdd(script: str, expect_rc: int = 0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.bdd"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return [json.loads(line) for line in r.stdout.strip().splitlines() if line.strip()]


def main():
    # De Morgan equivalence + exact satcount with skipped variables
    outs = run_bdd("""
VARS 5
VAR x0 0
VAR x2 2
VAR x4 4
APPLY a AND x0 x2
NOT lhs a
NOT nx0 x0
NOT nx2 x2
APPLY rhs OR nx0 nx2
EQUIV lhs rhs
SATCOUNT lhs
SATCOUNT x4
""")
    assert outs[0]["equal"] is True
    assert outs[1]["count"] == "24"  # 3/4 of 2^5 = 24
    assert outs[2]["count"] == "16"  # 1/2 of 2^5 = 16

    # Invalid missing VARS
    bad = run_bdd("VAR x0 0\n", expect_rc=1)
    assert bad[0]["ok"] is False and bad[0]["error"] == "INVALID"

    print("test_basic ok")


if __name__ == "__main__":
    main()
