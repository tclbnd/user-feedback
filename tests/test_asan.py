#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    lines = [
        "NODE 0 -1 500000 500000 8000 0 1 0",
        "NODE 1 0 250000 400000 4000 0 1 65536",
        "NODE 2 0 250000 400000 4000 1 2 65536",
    ]
    for i in range(1, 51):
        lines.append(f"PKT {i * 100} 1 500 {i}")
        lines.append(f"PKT {i * 100} 2 1000 {i}")
    lines += ["UPDATE 5000 1 300000 450000 4000 0 1", "FINISH"]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
        path = Path(f.name)
    try:
        r = subprocess.run([str(ROOT / "htbqos_asan"), "run", str(path)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        d = json.loads(r.stdout.strip().splitlines()[-1])
        assert d["total_sent_pkts"] == 100 and d["in_order"] is True
    finally:
        path.unlink(missing_ok=True)
    print("test_asan: OK")


if __name__ == "__main__":
    main()
