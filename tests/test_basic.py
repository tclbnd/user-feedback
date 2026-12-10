#!/usr/bin/env python3
"""Basic functional tests for N284 (lpdual)."""
import json
import math
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "lpdual"


def run_lp(text: str, expect_rc: int = 0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "m.lp"
        p.write_text(text, encoding="utf-8")
        r = subprocess.run([str(BIN), "solve", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return json.loads(r.stdout.strip())


def main():
    # 1. Optimal with bounds: min -3x0 - 2x1 s.t. x0 + x1 <= 4, 2x0 + x1 <= 5, 0 <= x0, x1
    # Optimal at x0=1, x1=3 -> obj = -9
    res = run_lp("""
DIMS 2 2
OBJ -3 -2
CON 0 <= 4 0:1 1:1
CON 1 <= 5 0:2 1:1
""")
    assert res["ok"] is True and res["status"] == "OPTIMAL"
    assert abs(res["objective"] - (-9.0)) < 1e-5
    assert abs(res["dual_objective"] - (-9.0)) < 1e-5

    # 2. Infeasible
    res2 = run_lp("""
DIMS 2 2
OBJ 1 1
CON 0 <= 2 0:1 1:1
CON 1 >= 5 0:1 1:1
""")
    assert res2["ok"] is True and res2["status"] == "INFEASIBLE"
    assert len(res2["farkas_y"]) == 2

    # 3. Unbounded
    res3 = run_lp("""
DIMS 2 1
OBJ -1 -2
CON 0 <= 5 0:1 1:-1
""")
    assert res3["ok"] is True and res3["status"] == "UNBOUNDED"
    assert len(res3["ray"]) == 2 and (-res3["ray"][0] - 2 * res3["ray"][1]) < -1e-6

    # 4. Invalid lb > ub
    bad = run_lp("DIMS 1 0\nOBJ 1\nBOUNDS 0 5 2\n", expect_rc=1)
    assert bad["ok"] is False and bad["error"] == "INVALID"

    print("test_basic ok")


if __name__ == "__main__":
    main()
