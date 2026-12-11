#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "walengine"


def run_script(lines):
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "db"
        sc = Path(td) / "sc.txt"
        sc.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(db), str(sc)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def test_tombstone_no_resurrection_and_torn_wal():
    outs = run_script([
        "PUT a v1",
        "FLUSH",
        "COMPACT 0",
        "COMPACT 1",         # a=v1 now in L2
        "DEL a",
        "FLUSH",
        "COMPACT 0",         # L0->L1 with L2 non-empty: tombstone MUST stay!
        "GET a",
        "PUT b v2",
        "CORRUPT_WAL_TAIL 13",
        "REOPEN",
        "GET a",
        "GET b",
    ])
    assert outs[0]["found"] is False, outs[0]
    assert outs[1]["found"] is False, outs[1]
    assert outs[2]["found"] is True and outs[2]["value"] == "v2", outs[2]


if __name__ == "__main__":
    test_tombstone_no_resurrection_and_torn_wal()
    print("basic tests passed")
