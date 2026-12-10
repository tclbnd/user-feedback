#!/usr/bin/env python3
"""Basic tests for raftsim."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "raftsim"


def run_case(lines, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def test_election_and_replication():
    outs = run_case([
        "INIT 3",
        "START_ELECTION 0",
        "STEP 4",
        "PROPOSE 0 a SET 10",
        "PROPOSE 0 a ADD 5",
        "STEP 4",
        "GET 0 a",
        "GET 1 a",
        "GET 2 a",
        "STATE",
    ])
    assert outs[0]["accepted"] is True and outs[1]["accepted"] is True
    assert outs[2]["value"] == 15 and outs[3]["value"] == 15 and outs[4]["value"] == 15
    st = outs[5]
    assert all(st["invariants"].values()), st


def test_minority_partition_cannot_commit():
    outs = run_case([
        "INIT 5",
        "START_ELECTION 0",
        "STEP 4",
        "PARTITION 0,1 | 2,3,4",
        "PROPOSE 0 x SET 99",
        "STEP 4",
        "START_ELECTION 2",
        "STEP 4",
        "PROPOSE 2 x SET 42",
        "STEP 4",
        "HEAL",
        "STEP 6",
        "GET 0 x",
        "GET 2 x",
        "STATE",
    ])
    assert outs[2]["value"] == 42 and outs[3]["value"] == 42
    assert all(outs[4]["invariants"].values())


if __name__ == "__main__":
    test_election_and_replication()
    test_minority_partition_cannot_commit()
    print("test_basic: OK")
