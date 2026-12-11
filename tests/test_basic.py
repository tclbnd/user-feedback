#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "datalog"


def run_dl(text: str, expect_rc: int = 0):
    with tempfile.NamedTemporaryFile("w", suffix=".dl", delete=False, encoding="utf-8") as f:
        f.write(text)
        p = Path(f.name)
    try:
        r = subprocess.run([str(BIN), "eval", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return [json.loads(line) for line in r.stdout.strip().splitlines() if line.strip()]
    finally:
        p.unlink(missing_ok=True)


def test_reach_and_negation():
    prog = """
    FACT node(1). FACT node(2). FACT node(3). FACT node(4).
    FACT edge(1, 2). FACT edge(2, 3). FACT edge(3, 1).
    RULE reach(X, Y) :- edge(X, Y).
    RULE reach(X, Z) :- edge(X, Y), reach(Y, Z).
    RULE from1(X) :- reach(1, X).
    RULE unreach(X) :- node(X), NOT from1(X).
    QUERY from1
    QUERY unreach
    """
    outs = run_dl(prog)
    assert len(outs) == 2
    assert outs[0]["predicate"] == "from1" and outs[0]["tuples"] == [[1], [2], [3]], outs[0]
    assert outs[1]["predicate"] == "unreach" and outs[1]["tuples"] == [[4]], outs[1]


def test_errors():
    outs = run_dl("FACT a(1).\nRULE p(X) :- a(X), NOT p(X).\nQUERY p\n", expect_rc=1)
    assert outs[0]["error"] == "UNSTRATIFIABLE", outs
    outs2 = run_dl("FACT a(1).\nRULE p(X, Y) :- a(X).\nQUERY p\n", expect_rc=1)
    assert outs2[0]["error"] == "UNSAFE_RULE", outs2


if __name__ == "__main__":
    test_reach_and_negation()
    test_errors()
    print("basic tests passed")
