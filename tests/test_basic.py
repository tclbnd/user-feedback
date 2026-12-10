#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_case(lines, binary="eufsmt", expect_rc=0):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
        path = Path(f.name)
    try:
        r = subprocess.run([str(ROOT / binary), "run", str(path)], capture_output=True, text=True, timeout=15)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
    finally:
        path.unlink(missing_ok=True)


def test_single_theory_euf():
    outs = run_case([
        "CASE eq_unsat",
        "a = b",
        "b = c",
        "f(a) != f(c)",
        "SOLVE",
        "CASE eq_sat",
        "a = b",
        "f(a) = y",
        "SOLVE",
    ])
    assert outs[0]["status"] == "UNSAT" and len(outs[0]["core"]) >= 1
    assert outs[1]["status"] == "SAT" and outs[1]["verified"] is True
    assert outs[1]["model"]["a"] == outs[1]["model"]["b"]


def test_single_theory_diff():
    outs = run_case([
        "CASE diff_unsat",
        "x - y <= 2",
        "y - z <= 3",
        "z - x <= -6",
        "SOLVE",
        "CASE diff_sat",
        "x - y <= 2",
        "y - z <= 3",
        "z - x <= -4",
        "SOLVE",
    ])
    assert outs[0]["status"] == "UNSAT"
    assert outs[1]["status"] == "SAT" and outs[1]["verified"] is True
    m = outs[1]["model"]
    assert m["x"] - m["y"] <= 2 and m["y"] - m["z"] <= 3 and m["z"] - m["x"] <= -4


if __name__ == "__main__":
    test_single_theory_euf()
    test_single_theory_diff()
    print("test_basic: OK")
