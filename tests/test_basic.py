#!/usr/bin/env python3
"""Basic tests for colscan."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "colscan"


def run_cmd(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, capture_output=True, text=True, timeout=20)
    assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_encode_decode_query():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        tsv = td / "data.tsv"
        rows = ["ts:INT\ttenant:STR\tstatus:INT\tamount:INT"]
        for i in range(100):
            amt = "\\N" if i % 10 == 0 else str(i * 10 - 200)
            rows.append(f"{1000 + i * 5}\tt{i % 3}\t{200 if i < 60 else 500}\t{amt}")
        tsv.write_text("\n".join(rows) + "\n", encoding="ascii")
        outbin = td / "data.colbin"
        enc = run_cmd(["encode", str(tsv), str(outbin)])
        assert enc["rows"] == 100 and enc["cols"] == 4
        dec = run_cmd(["decode", str(outbin)])
        assert dec["valid"] is True and dec["rows"] == 100 and dec["null_cells"] == 10

        q = td / "q.txt"
        q.write_text("WHERE status EQ 200\nGROUP_BY tenant\nAGG COUNT *\n", encoding="ascii")
        res = run_cmd(["query", str(outbin), str(q)])
        assert res["matched_rows"] == 60 and res["result"] == {"t0": 20, "t1": 20, "t2": 20}, res


if __name__ == "__main__":
    test_encode_decode_query()
    print("test_basic: OK")
