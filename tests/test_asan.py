import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "domtree_asan"
TMP_DIR = ROOT / ".tmp"
TMP_DIR.mkdir(exist_ok=True)
tempfile.tempdir = str(TMP_DIR)


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        lines = ["GRAPH 16 0"]
        for i in range(15):
            lines.append(f"EDGE {i} {i + 1}")
        lines += ["EDGE 5 2", "EDGE 10 10", "EDGE 1 4", "QUERY", "DEL 5 2", "QUERY"]
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        rows = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert len(rows) == 2 and rows[0]["reachable"] == 16
    print("test_asan OK")


if __name__ == "__main__":
    main()
