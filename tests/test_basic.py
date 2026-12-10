#!/usr/bin/env python3
"""Basic test suite for crdttext."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "crdttext"
TMP = ROOT / ".tmp"


def run_case(lines, expect_rc=0):
    TMP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def test_concurrent_same_pos():
    outs = run_case([
        "INIT 3",
        "LOCAL_INS 0 0 base",
        "DELIVER_RANGE 1 4 1 FWD",
        "DELIVER_RANGE 1 4 2 FWD",
        # Replicas 0, 1, 2 concurrently insert at position 0 (virtual root)
        "LOCAL_INS 0 0 X",
        "LOCAL_INS 1 0 Y",
        "LOCAL_INS 2 0 Z",
        "SYNC_ALL REV",
        "TEXT 0",
        "TEXT 1",
        "TEXT 2",
        "CONVERGED",
    ])
    t0, t1, t2, conv = outs[-4:]
    assert conv["all_equal"] is True and conv["pending_total"] == 0, conv
    assert t0["text"] == t1["text"] == t2["text"], (t0, t1, t2)
    # ts=5 for all three (clock was 4 after base); higher site comes first: site 2 (Z), site 1 (Y), site 0 (X)
    assert t0["text"] == "ZYXbase", t0


def test_out_of_order_and_delete_before_insert():
    outs = run_case([
        "INIT 2",
        "LOCAL_INS 0 0 abcde",  # seq 1..5
        "LOCAL_DEL 0 1 2",      # seq 6..7 delete b, c
        # Deliver deletes first, then inserts in reverse order to replica 1!
        "DELIVER_RANGE 6 7 1 FWD",
        "DELIVER_RANGE 1 5 1 REV",
        "TEXT 0",
        "TEXT 1",
        "CONVERGED",
    ])
    t0, t1, conv = outs[-3:]
    assert conv["all_equal"] is True and conv["pending_total"] == 0
    assert t0["text"] == "ade" and t1["text"] == "ade", (t0, t1)
    assert t1["tombstones"] == 2 and t1["nodes"] == 5, t1


def test_invalid():
    outs = run_case(["INIT 2", "LOCAL_INS 0 3 bad"], expect_rc=1)
    assert outs[-1]["error"] == "INVALID"


if __name__ == "__main__":
    test_concurrent_same_pos()
    test_out_of_order_and_delete_before_insert()
    test_invalid()
    print("basic tests passed")
