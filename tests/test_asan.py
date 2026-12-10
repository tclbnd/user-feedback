import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ebrhash_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "asan.txt"
        lines = ["INIT 8", "PIN 0"] + [f"PUT {i} {i * 7}" for i in range(40)] + [
            "DEL 5", "PUT 10 999", "RESIZE_START", "RESIZE_STEP 4", "GET 10", "UNPIN 0", "RECLAIM", "SNAPSHOT"
        ]
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"rc={r.returncode} err={r.stderr}"
        assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
        rows = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
        assert rows[0]["found"] and rows[0]["val"] == 999
    print("test_asan OK")


if __name__ == "__main__":
    main()
