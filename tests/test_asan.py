#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    lines = [r"INIT line0\nline1\nline2\n"]
    for i in range(60):
        lines.append(f"INS 0 x{i}_")
        if i % 10 == 0:
            lines.append(f"SNAP snap{i}")
        lines.append("DEL 0 2")
    lines += ["UNDO", "UNDO", "REDO", "SNAP_STATS snap0", "STATS"]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        path = Path(f.name)
    try:
        r = subprocess.run([str(ROOT / "piecetable_asan"), "run", str(path)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        outs = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert outs[-1]["snapshots"] == 6
    finally:
        path.unlink(missing_ok=True)
    print("test_asan: OK")


if __name__ == "__main__":
    main()
