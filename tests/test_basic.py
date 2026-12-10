#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_script(lines, binary="piecetable", expect_rc=0):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        path = Path(f.name)
    try:
        r = subprocess.run([str(ROOT / binary), "run", str(path)], capture_output=True, text=True, timeout=15)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return [json.loads(line) for line in r.stdout.strip().splitlines() if line.strip()]
    finally:
        path.unlink(missing_ok=True)


def test_ascii_edit_and_positions():
    outs = run_script([
        r"INIT alpha\nbeta\ngamma",
        r"INS 5 _one",
        "BYTE_TO_POS 10",
        "POS_TO_OFFSET 1 2",
        "SLICE 10 4",
        "DEL 5 4",
        "STATS",
    ])
    assert outs[0] == {"bytes": 16, "chars": 16, "lines": 3}
    assert outs[1] == {"bytes": 20, "chars": 20, "lines": 3}
    assert outs[2] == {"byte": 10, "char": 10, "line": 1, "col": 0}
    assert outs[3] == {"line": 1, "col": 2, "byte": 12, "char": 12}
    assert bytes.fromhex(outs[4]["hex"]).decode("utf-8") == "beta"
    assert outs[5] == {"bytes": 16, "chars": 16, "lines": 3}
    assert outs[6]["undo_depth"] == 2 and outs[6]["redo_depth"] == 0


def test_undo_redo_and_snapshot():
    outs = run_script([
        r"INIT hello\nworld",
        "SNAP s0",
        r"INS 5 _mid",
        "UNDO",
        "REDO",
        "SNAP_SLICE s0 0 5",
        "RESTORE s0",
        "SLICE 0 11",
    ])
    assert outs[1]["snap"] == "s0" and outs[1]["bytes"] == 11
    assert outs[2]["bytes"] == 15
    assert outs[3]["applied"] is True and outs[3]["bytes"] == 11
    assert outs[4]["applied"] is True and outs[4]["bytes"] == 15
    assert bytes.fromhex(outs[5]["hex"]).decode("utf-8") == "hello"
    assert outs[6]["bytes"] == 11
    assert bytes.fromhex(outs[7]["hex"]).decode("utf-8") == "hello\nworld"


if __name__ == "__main__":
    test_ascii_edit_and_positions()
    test_undo_redo_and_snapshot()
    print("test_basic: OK")
