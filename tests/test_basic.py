#!/usr/bin/env python3
"""Basic tests for polybool."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "polybool"


def run_case(lines, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def test_overlapping_squares():
    outs = run_case([
        "POLY A 1", "RING 4", "0 0", "4 0", "4 4", "0 4",
        "POLY B 1", "RING 4", "2 2", "6 2", "6 6", "2 6",
        "OP UNION", "OP INTERSECT", "OP DIFF", "OP XOR",
        "QUERY 3 3", "QUERY 2 2", "QUERY 10 10",
    ])
    assert outs[0]["area_num"] == "28" and outs[0]["area_den"] == "1"
    assert outs[1]["area_num"] == "4" and outs[1]["area_den"] == "1"
    assert outs[2]["area_num"] == "12" and outs[2]["area_den"] == "1"
    assert outs[3]["area_num"] == "24" and outs[3]["area_den"] == "1"
    assert outs[4]["pos"] == "OUTSIDE"
    assert outs[5]["pos"] == "BOUNDARY"
    assert outs[6]["pos"] == "OUTSIDE"


def test_polygon_with_hole():
    outs = run_case([
        "POLY A 2",
        "RING 4", "0 0", "10 0", "10 10", "0 10",
        "RING 4", "3 3", "7 3", "7 7", "3 7",
        "POLY B 1",
        "RING 4", "4 4", "6 4", "6 6", "4 6",
        "OP UNION", "QUERY 5 5", "QUERY 3 5",
    ])
    assert outs[0]["area_num"] == "88" and outs[0]["area_den"] == "1"
    assert outs[0]["outer_rings"] == 2 and outs[0]["hole_rings"] == 1
    assert outs[1]["pos"] == "INSIDE"
    assert outs[2]["pos"] == "BOUNDARY"


if __name__ == "__main__":
    test_overlapping_squares()
    test_polygon_with_hole()
    print("test_basic: OK")
