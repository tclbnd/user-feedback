#!/usr/bin/env python3
"""ASan + UBSan stress check for rtreeknn."""
import json
import random
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "rtreeknn_asan"


def main():
    rng = random.Random(2026)
    lines = []
    for i in range(600):
        x = rng.randint(-5000, 5000)
        y = rng.randint(-5000, 5000)
        lines.append(f"INSERT {i} {x} {y} {x + rng.randint(0, 40)} {y + rng.randint(0, 40)}")
    for i in range(0, 600, 3):
        lines.append(f"DELETE {i}")
    for i in range(1, 600, 3):
        x = rng.randint(-5000, 5000)
        y = rng.randint(-5000, 5000)
        lines.append(f"UPDATE {i} {x} {y} {x + 15} {y + 15}")
    lines.append("KNN 0 0 10")
    lines.append("RANGE -500 -500 500 500")
    lines.append("STATS")

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"rc={r.returncode}\nerr={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[-1]["size"] == 400 and outs[-3]["count"] == 10, outs[-3:]
    print("asan tests passed")


if __name__ == "__main__":
    main()
