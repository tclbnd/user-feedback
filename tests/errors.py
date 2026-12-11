#!/usr/bin/env python3
"""Malformed-script handling: uniform exit code 1 and INVALID marker."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bddsat"

BAD = [
    "",
    "VAR x 0\n",
    "VARS 0\n",
    "VARS 121\n",
    "VARS abc\n",
    "VARS 3\nVARS 3\n",
    "VARS 3\nVAR x 3\n",
    "VARS 3\nVAR x 0\nSATCOUNT nope\n",
    "VARS 3\nNOT x x\n",
    "VARS 3\nVAR x 0\nAPPLY y NAND x x\n",
    "VARS 3\nVAR x 0\nRESTRICT y x 0 2\n",
    "VARS 3\nVAR x 0\nEXISTS y x 4\n",
    "VARS 3\nVAR x 0\nRENAME y x 0:5\n",
    "VARS 3\nVAR x 0\nRENAME y x 0\n",
    "VARS 3\nVAR x 0\nDEL z\n",
    "VARS 3\nVAR x 0\nSATCOUNT x 0\n",
    "VARS 3\nBOGUS\n",
    "VARS 3\nVAR x 0\nGC extra\n",
    "VARS 3\nVAR x 0\nEQUIV x\n",
    "VARS 3\nVAR x 0\nAPPLY y AND x\n",
    "VARS 3\nVAR x 0\nCONST c 2\n",
]

GOOD = [
    "VARS 1\nCONST t 1\nSATCOUNT t\n",
    "VARS 120\nCONST t 1\nSATCOUNT t\n",
    "  # comment\nVARS 2\n\nVAR x 0  # trailing\nSATCOUNT x\n",
    "VARS 2\nVAR x 0\nDEL x\nCONST x 1\nSATCOUNT x\n",
]


def run(script):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.bdd"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                           text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr


def main():
    for s in BAD:
        rc, out, err = run(s)
        assert rc == 1, (s, rc, out, err)
        assert "Sanitizer" not in err, (s, err)
        lines = [x for x in out.strip().splitlines() if x.strip()]
        assert lines, (s, out)
        last = json.loads(lines[-1])
        assert last == {"ok": False, "error": "INVALID"}, (s, out)
    for s in GOOD:
        rc, out, err = run(s)
        assert rc == 0, (s, rc, out, err)
    rc, out, err = run("VARS 2\nVAR x 0\nVAR x 1\nSATCOUNT x\n")
    assert rc == 0 and json.loads(out.strip())["count"] == "2"
    print("errors ok")


if __name__ == "__main__":
    main()
