#!/usr/bin/env python3
"""Basic test suite for satcdcl."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "satcdcl"


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    assert r.returncode == expect_rc, f"{args}: rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_sat_and_unsat_with_rup_proof():
    with tempfile.TemporaryDirectory() as td:
        sat_cnf = Path(td) / "sat.cnf"
        sat_cnf.write_text("p cnf 3 3\n1 2 0\n-1 3 0\n-2 -3 0\n", encoding="utf-8")
        res = run_bin(["solve", str(sat_cnf)])
        assert res["status"] == "SAT" and len(res["model"]) == 3, res

        # PHP(4,3) UNSAT -> produce RUP proof and verify it!
        php_cnf = Path(td) / "php43.cnf"
        clauses = []
        def v(p, h): return p * 3 + h + 1
        for p in range(4):
            clauses.append(" ".join(str(v(p, h)) for h in range(3)) + " 0")
        for h in range(3):
            for p1 in range(4):
                for p2 in range(p1 + 1, 4):
                    clauses.append(f"-{v(p1, h)} -{v(p2, h)} 0")
        php_cnf.write_text(f"p cnf 12 {len(clauses)}\n" + "\n".join(clauses) + "\n", encoding="utf-8")
        proof = Path(td) / "php43.rup"
        res_u = run_bin(["solve", str(php_cnf), str(proof)])
        assert res_u["status"] == "UNSAT" and proof.exists(), res_u
        ver = run_bin(["verify", str(php_cnf), str(proof)])
        assert ver["valid"] is True, ver


if __name__ == "__main__":
    test_sat_and_unsat_with_rup_proof()
    print("basic tests passed")
