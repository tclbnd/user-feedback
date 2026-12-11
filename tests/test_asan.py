#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "datalog_asan"


def main():
    prog = """
    FACT n("a"). FACT n("b"). FACT n("c").
    FACT e("a", "b"). FACT e("b", "c").
    RULE r(X, Y) :- e(X, Y).
    RULE r(X, Z) :- e(X, Y), r(Y, Z).
    RULE has_in(Y) :- r(_, Y).
    RULE roots(X) :- n(X), NOT has_in(X).
    QUERY roots
    """
    with tempfile.NamedTemporaryFile("w", suffix=".dl", delete=False, encoding="utf-8") as f:
        f.write(prog)
        p = Path(f.name)
    try:
        r = subprocess.run([str(BIN), "eval", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "ERROR: AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
        out = json.loads(r.stdout.strip().splitlines()[-1])
        assert out["tuples"] == [["a"]], out
    finally:
        p.unlink(missing_ok=True)
    print("asan tests passed")


if __name__ == "__main__":
    main()
