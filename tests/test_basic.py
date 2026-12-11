import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def solve_cnf(text, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "f.cnf"
        p.write_text(text, encoding="utf-8")
        r = subprocess.run([str(ROOT / "cdclsat"), "solve", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return json.loads(r.stdout.strip())


def main():
    sat = solve_cnf("c basic sat\np cnf 3 3\n1 2 0\n-1 3 0\n-2 -3 0\n")
    assert sat["ok"] is True and sat["status"] == "SAT" and sat["verified"] is True
    assert len(sat["model"]) == 3

    unsat = solve_cnf("c basic unsat\np cnf 2 4\n1 2 0\n1 -2 0\n-1 2 0\n-1 -2 0\n")
    assert unsat["ok"] is True and unsat["status"] == "UNSAT" and unsat["model"] == []

    bad = subprocess.run([str(ROOT / "cdclsat"), "unknown"], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert bad.returncode == 1 and json.loads(bad.stdout.strip()) == {"ok": False, "error": "INVALID"}
    print("test_basic OK")


if __name__ == "__main__":
    main()
