#!/usr/bin/env python3
"""Basic tests for rtreeknn."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "rtreeknn"


def run_case(lines, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def test_range_knn_update_delete():
    outs = run_case([
        "INSERT 10 0 0 10 10",
        "INSERT 5 10 0 20 10",
        "INSERT 20 15 15 25 25",
        "INSERT 3 5 5 5 5",
        "RANGE 10 10 15 15",
        "KNN 5 5 3",
        "UPDATE 10 100 100 110 110",
        "DELETE 3",
        "KNN 5 5 3",
        "STATS",
    ])
    r1, k1, u1, d1, k2, st = outs
    assert r1["ids"] == [5, 10, 20], r1
    assert k1["items"] == [[3, 0], [10, 0], [5, 25]], k1
    assert u1["found"] is True and d1["found"] is True
    assert k2["items"][0] == [5, 25] and k2["items"][1][0] == 20 and k2["items"][2][0] == 10, k2
    assert st["size"] == 3 and st["height"] >= 1, st


def test_invalid():
    outs = run_case(["INSERT 1 10 0 5 10"], expect_rc=1)
    assert outs[-1]["error"] == "INVALID"


if __name__ == "__main__":
    test_range_knn_update_delete()
    test_invalid()
    print("basic tests passed")
