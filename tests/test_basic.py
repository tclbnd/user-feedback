#!/usr/bin/env python3
"""Basic test suite for tsgorilla."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "tsgorilla"


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    assert r.returncode == expect_rc, f"{args}: rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_encode_query_rollup_special_floats():
    with tempfile.TemporaryDirectory() as td:
        inp = Path(td) / "in.txt"
        tsg = Path(td) / "out.tsg"
        lines = [
            "1 1000 0x8000000000000000",  # -0.0
            "1 2000 0x0000000000000000",  # +0.0
            "1 3000 0x000000000000002b",  # subnormal
            "1 4000 42.5",
            "1 5000 42.5",
            "1 6000 43.25",
            "2 1000 10.0",
            "2 2000 20.0",
        ]
        inp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        enc = run_bin(["encode", str(inp), str(tsg)])
        assert enc["ok"] is True and enc["points"] == 8, enc

        q = run_bin(["query", str(tsg), "1", "1000", "6000"])
        assert q["ok"] is True and q["count"] == 6, q
        assert q["points"][0] == [1000, "0x8000000000000000"], q["points"][0]
        assert q["points"][1] == [2000, "0x0000000000000000"], q["points"][1]
        assert q["points"][2] == [3000, "0x000000000000002b"], q["points"][2]

        ro = run_bin(["rollup", str(tsg), "1", "1000", "6000", "3000"])
        assert ro["ok"] is True and ro["bucket_count"] == 2, ro
        assert ro["buckets"][0][0] == 1000 and ro["buckets"][0][1] == 3, ro
        assert ro["buckets"][1][0] == 4000 and ro["buckets"][1][1] == 3, ro


def test_corrupt_detection():
    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "bad.tsg"
        bad.write_bytes(b"TSG1" + b"\x00" * 60)
        res = run_bin(["inspect", str(bad)], expect_rc=1)
        assert res["ok"] is False and res["error"] == "CORRUPT", res


if __name__ == "__main__":
    test_encode_query_rollup_special_floats()
    test_corrupt_detection()
    print("basic tests passed")
