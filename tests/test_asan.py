#!/usr/bin/env python3
"""ASan / UBSan smoke test."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    with tempfile.TemporaryDirectory() as td:
        cfg = Path(td) / "asan.json"
        cfg.write_text(json.dumps({
            "case": "mms_dirichlet",
            "nx": 9,
            "ny": 9,
            "steps": 10,
            "dt": 0.002,
            "dx": 0.1,
            "dy": 0.1,
        }), encoding="utf-8")
        r = subprocess.run([str(ROOT / "pdesolver_asan"), "solve", str(cfg)], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        j = json.loads(r.stdout.strip().splitlines()[-1])
        assert j["ok"] is True
    print("test_asan OK")


if __name__ == "__main__":
    main()
