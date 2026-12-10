#!/usr/bin/env python3
"""ASan + UBSan check for satcdcl."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "satcdcl_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        # PHP(6,5) UNSAT + RUP proof verification under ASan/UBSan
        clauses = []
        def v(p, h): return p * 5 + h + 1
        for p in range(6):
            clauses.append(" ".join(str(v(p, h)) for h in range(5)) + " 0")
        for h in range(5):
            for p1 in range(6):
                for p2 in range(p1 + 1, 6):
                    clauses.append(f"-{v(p1, h)} -{v(p2, h)} 0")
        cnf = Path(td) / "php65.cnf"
        prf = Path(td) / "php65.rup"
        cnf.write_text(f"p cnf 30 {len(clauses)}\n" + "\n".join(clauses) + "\n", encoding="utf-8")
        r1 = subprocess.run([str(BIN), "solve", str(cnf), str(prf)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        assert json.loads(r1.stdout.strip().splitlines()[-1])["status"] == "UNSAT"
        r2 = subprocess.run([str(BIN), "verify", str(cnf), str(prf)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)
        assert json.loads(r2.stdout.strip().splitlines()[-1])["valid"] is True
    print("asan tests passed")


if __name__ == "__main__":
    main()
