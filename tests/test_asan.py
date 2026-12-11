#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "earley_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        gp = Path(td) / "g.txt"
        tp = Path(td) / "t.txt"
        gp.write_text("START E\nRULE E -> E + E\nRULE E -> n\n", encoding="utf-8")
        tp.write_text(" + ".join(["n"] * 12), encoding="utf-8")
        r = subprocess.run([str(BIN), "parse", str(gp), str(tp)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "ERROR: AddressSanitizer" not in r.stderr and "runtime error:" not in r.stderr, r.stderr
        out = json.loads(r.stdout.strip().splitlines()[-1])
        assert out["accepted"] is True and out["trees"] == "58786", out
    print("asan tests passed")


if __name__ == "__main__":
    main()
