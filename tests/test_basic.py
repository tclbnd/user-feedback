#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "earley"


def run_parse(grammar: str, tokens: str, expect_rc: int = 0):
    with tempfile.TemporaryDirectory() as td:
        gp = Path(td) / "g.txt"
        tp = Path(td) / "t.txt"
        gp.write_text(grammar, encoding="utf-8")
        tp.write_text(tokens, encoding="utf-8")
        r = subprocess.run([str(BIN), "parse", str(gp), str(tp)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
        return json.loads(r.stdout.strip().splitlines()[-1])


def test_catalan_and_nullable():
    g = "START E\nRULE E -> E + E\nRULE E -> n\n"
    r = run_parse(g, "n + n + n + n + n")
    assert r["accepted"] is True and r["cyclic"] is False and r["trees"] == "14", r

    g2 = "START S\nRULE S -> A B c\nRULE A -> EPS\nRULE B -> EPS\n"
    r2 = run_parse(g2, "c")
    assert r2["accepted"] is True and r2["trees"] == "1", r2

    r3 = run_parse(g, "n + + n")
    assert r3["accepted"] is False and r3["error_pos"] == 2, r3


def test_cyclic():
    g = "START S\nRULE S -> A\nRULE A -> B\nRULE B -> A\nRULE B -> a\n"
    r = run_parse(g, "a")
    assert r["accepted"] is True and r["cyclic"] is True and r["trees"] == "INF", r


if __name__ == "__main__":
    test_catalan_and_nullable()
    test_cyclic()
    print("basic tests passed")
