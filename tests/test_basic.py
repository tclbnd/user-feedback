#!/usr/bin/env python3
"""Basic small-grid low-CFL smoke tests."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    with tempfile.TemporaryDirectory() as td:
        cfg = Path(td) / "small.json"
        # Tiny grid + tiny dt so explicit starter stays stable for basic smoke check
        cfg.write_text(json.dumps({
            "case": "mms_dirichlet",
            "nx": 9,
            "ny": 9,
            "steps": 20,
            "dt": 0.002,
            "dx": 0.1,
            "dy": 0.1,
            "vx": 0.0,
            "vy": 0.0,
            "r": 0.0,
        }), encoding="utf-8")
        r = subprocess.run([str(ROOT / "pdesolver"), "solve", str(cfg)], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, f"rc={r.returncode} out={r.stdout} err={r.stderr}"
        j = json.loads(r.stdout.strip().splitlines()[-1])
        assert j["ok"] is True
        assert j["l2_error"] < 0.05, j

    bad = subprocess.run([str(ROOT / "pdesolver"), "unknown"], cwd=ROOT, capture_output=True, text=True)
    assert bad.returncode == 1
    assert json.loads(bad.stdout.strip()) == {"ok": False, "error": "INVALID"}
    print("test_basic OK")


if __name__ == "__main__":
    main()
