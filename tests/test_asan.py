import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "lockmgr_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        p.write_text("\n".join([
            "BEGIN 1",
            "BEGIN 2",
            "LOCK 1 db:0 IX",
            "LOCK 2 db:0 IS",
            "LOCK 1 db:0/tbl:0 X",
            "LOCK 2 db:0/tbl:0 S",
            "COMMIT 1",
            "COMMIT 2",
        ]) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        rows = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert len(rows) == 6
    print("test_asan OK")


if __name__ == "__main__":
    main()
