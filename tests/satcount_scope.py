#!/usr/bin/env python3
"""Exact 128-bit SATCOUNT and large-scope coverage for bddsat."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bddsat"


def run(script, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.bdd"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                           text=True, timeout=120)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return [json.loads(x) for x in r.stdout.strip().splitlines()]


def main():
    # TRUE over 120 variables: 2**120 must be exact.
    outs = run("VARS 120\nCONST t 1\nSATCOUNT t\n")
    assert outs[0]["count"] == str(2 ** 120), outs[0]

    # x119 projected over 120 variables.
    outs = run("VARS 120\nVAR x 119\nSATCOUNT x\nSATCOUNT x 120\n")
    assert outs[0]["count"] == str(2 ** 119), outs[0]
    assert outs[0]["nodes"] == 1

    # Empty formula.
    outs = run("VARS 7\nCONST f 0\nSATCOUNT f\n")
    assert outs[0]["count"] == "0" and outs[0]["nodes"] == 0

    # Explicit scope equal to and larger than VARS.
    outs = run("VARS 3\nVAR a 0\nSATCOUNT a\nSATCOUNT a 3\nSATCOUNT a 60\n")
    assert outs[0]["count"] == "4"
    assert outs[1]["count"] == "4"
    assert outs[2]["count"] == str(2 ** 59)

    # Scope smaller than the highest variable index is rejected.
    outs = run("VARS 4\nVAR a 3\nSATCOUNT a 3\n", expect_rc=1)
    assert outs[0] == {"ok": False, "error": "INVALID"}

    # 100-variable conjunction with skipped variables -> exact count.
    lines = ["VARS 100"]
    for i in range(0, 100, 2):
        lines.append("VAR v%d %d" % (i, i))
    acc = "v0"
    for i in range(2, 100, 2):
        lines.append("APPLY a%d AND %s v%d" % (i, acc, i))
        acc = "a%d" % i
    lines.append("SATCOUNT %s" % acc)
    lines.append("SATCOUNT %s 120" % acc)
    outs = run("\n".join(lines) + "\n")
    assert outs[0]["count"] == str(2 ** 50), outs[0]
    assert outs[1]["count"] == str(2 ** 70)

    print("satcount_scope ok")


if __name__ == "__main__":
    main()
