#!/usr/bin/env python3
"""Basic test suite for regexnfa."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "regexnfa"


def run_case(lines, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]


def test_captures_greedy_lazy_and_redos():
    outs = run_case([
        "FULLMATCH\t(a+?)(a+)\taaaaa",
        "FULLMATCH\t(ab|a)(bc|c)\tabc",
        "SEARCH\tuser=(\\w+)-(\\d+)\txxx user=alice-42 yyy",
        "FINDALL\t[a-z]+\t12ab34cd56e",
        "FULLMATCH\t(a+)+b\t" + "a" * 80,
        "COMPILE_BAD\t(abc",
    ])
    assert outs[0]["matched"] and outs[0]["groups"] == [[0, 5], [0, 1], [1, 5]], outs[0]
    assert outs[1]["matched"] and outs[1]["groups"] == [[0, 3], [0, 2], [2, 3]], outs[1]
    assert outs[2]["matched"] and outs[2]["groups"] == [[4, 17], [9, 14], [15, 17]], outs[2]
    assert outs[3]["matches"] == [[2, 4], [6, 8], [10, 11]], outs[3]
    assert outs[4]["matched"] is False, outs[4]
    assert outs[5]["rejected"] is True, outs[5]


if __name__ == "__main__":
    test_captures_greedy_lazy_and_redos()
    print("basic tests passed")
