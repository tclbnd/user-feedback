#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "walengine_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "db"
        sc = Path(td) / "sc.txt"
        sc.write_text(
            "PUT k1 old\nSNAPSHOT 1\nPUT k1 new\nFLUSH\nCOMPACT 0\nCOMPACT 1\n"
            "GET_AT 1 k1\nGET k1\nRELEASE_SNAP 1\nDEL k1\nFLUSH\nCOMPACT 0\nCOMPACT 1\nGET k1\n",
            encoding="utf-8",
        )
        r = subprocess.run([str(BIN), "run", str(db), str(sc)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[1]["value"] == "old" and outs[2]["value"] == "new" and outs[3]["found"] is False, outs
    print("asan tests passed")


if __name__ == "__main__":
    main()
