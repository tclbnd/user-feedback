#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    lines = [
        "CASE asan_eq",
        "a = b",
        "b = c",
        "f(a) = g(b)",
        "SOLVE",
        "CASE asan_diff",
        "x - y <= 1",
        "y - z <= 2",
        "z - x <= -4",
        "SOLVE",
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
        path = Path(f.name)
    try:
        r = subprocess.run([str(ROOT / "eufsmt_asan"), "run", str(path)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[0]["status"] == "SAT" and outs[1]["status"] == "UNSAT"
    finally:
        path.unlink(missing_ok=True)
    print("test_asan: OK")


if __name__ == "__main__":
    main()
