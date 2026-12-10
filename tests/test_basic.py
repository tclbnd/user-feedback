#!/usr/bin/env python3
"""Basic tests for diffpatch."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "diffpatch"


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, capture_output=True, text=True, timeout=20)
    assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_diff_apply_roundtrip():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a = td / "a.txt"
        b = td / "b.txt"
        p = td / "p.diff"
        o = td / "o.txt"
        a.write_text("alpha\nbeta\ngamma\ndelta\nepsilon\n", encoding="ascii")
        b.write_text("alpha\nbeta_mod\ngamma\ndelta\ninserted\nepsilon\n", encoding="ascii")
        d = run_bin(["diff", str(a), str(b), str(p)])
        assert d["edit_distance"] == 3 and d["insertions"] == 2 and d["deletions"] == 1, d
        ap = run_bin(["apply", str(a), str(p), str(o)])
        assert ap["ok"] is True and o.read_text(encoding="ascii") == b.read_text(encoding="ascii")


def test_merge3_clean_and_conflict():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        base = td / "base.txt"
        ours = td / "ours.txt"
        theirs = td / "theirs.txt"
        out = td / "out.txt"
        base.write_text("l1\nl2\nl3\nl4\nl5\n", encoding="ascii")
        ours.write_text("l1_o\nl2\nl3_same\nl4\nl5\n", encoding="ascii")
        theirs.write_text("l1\nl2\nl3_same\nl4\nl5_t\n", encoding="ascii")
        m = run_bin(["merge3", str(base), str(ours), str(theirs), str(out)])
        assert m["clean"] is True and m["conflicts"] == 0 and m["convergent_merges"] == 1, m
        assert out.read_text(encoding="ascii") == "l1_o\nl2\nl3_same\nl4\nl5_t\n"


if __name__ == "__main__":
    test_diff_apply_roundtrip()
    test_merge3_clean_and_conflict()
    print("test_basic: OK")
