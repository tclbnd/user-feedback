#!/usr/bin/env python3
"""Basic functional tests for N283 (cssflex)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "cssflex"


def run_layout(script: str, expect_rc: int = 0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "layout", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return json.loads(r.stdout.strip())


def by_id(res):
    return {n["id"]: n for n in res["nodes"]}


def approx(a, b, tol=1e-3):
    assert abs(a - b) <= tol, f"got {a}, expected {b}"


def main():
    # 1. Basic row grow with cgap and pad
    res = run_layout("""
VIEWPORT 600 200
NODE root - dir=row pad=10,10,10,10 cgap=20 h=100
NODE a root grow=1 basis=0
NODE b root grow=2 basis=0
""")
    assert res["ok"] is True and res["node_count"] == 3
    m = by_id(res)
    # inner_w = 580, gap = 20 -> 560 split 1:2 -> 186.6667 and 373.3333
    approx(m["a"]["x"], 10.0)
    approx(m["a"]["w"], 560.0 / 3.0)
    approx(m["a"]["h"], 80.0)
    approx(m["b"]["x"], 10.0 + 560.0 / 3.0 + 20.0)
    approx(m["b"]["w"], 1120.0 / 3.0)

    # 2. Wrap multiline + order
    res2 = run_layout("""
VIEWPORT 200 300
NODE root - dir=row wrap=wrap rgap=10 cgap=10
NODE n1 root w=90 h=40 order=2
NODE n2 root w=90 h=40 order=1
NODE n3 root w=90 h=50 order=3
""")
    m2 = by_id(res2)
    approx(m2["n2"]["x"], 0.0)
    approx(m2["n2"]["y"], 0.0)
    approx(m2["n1"]["x"], 100.0)
    approx(m2["n1"]["y"], 0.0)
    approx(m2["n3"]["x"], 0.0)
    approx(m2["n3"]["y"], 50.0)
    approx(m2["root"]["h"], 100.0)

    # 3. Invalid script
    bad = run_layout("VIEWPORT -10 100\nNODE root -\n", expect_rc=1)
    assert bad["ok"] is False and bad["error"] == "INVALID"

    print("test_basic ok")


if __name__ == "__main__":
    main()
