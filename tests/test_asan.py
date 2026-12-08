import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "pagewal_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        # Torn page recovery + concurrent readers/writers under ASan/UBSan
        ops = d / "asan_ops.txt"
        ops.write_text(
            "BEGIN 1\nPUT 1 k1 v1\nPUT 1 k2 v2\nCOMMIT 1\nFLUSH\n"
            "BEGIN 2\nPUT 2 k1 dirty_uncommitted\nFLUSH\n"
            "CRASH_TORN k1\nGET 0 k1\nDUMP\n",
            encoding="utf-8",
        )
        r = subprocess.run([str(BIN), "script", str(d / "db1"), str(ops)], capture_output=True, text=True)
        if r.returncode != 0 or "Sanitizer" in r.stderr or "runtime error" in r.stderr:
            sys.exit(f"asan script failed: rc={r.returncode} out={r.stdout[:200]} err={r.stderr[:300]}")
        lines = [json.loads(l) for l in r.stdout.strip().splitlines()]
        if lines[0].get("val") != "v1":
            sys.exit(f"expected k1=v1 after torn+steal recovery, got {lines[0]}")

        rb = subprocess.run([str(BIN), "bench", str(d / "db2")], capture_output=True, text=True)
        if rb.returncode != 0 or "Sanitizer" in rb.stderr or "runtime error" in rb.stderr:
            sys.exit(f"asan bench failed: rc={rb.returncode} err={rb.stderr[:300]}")
    print("asan pagewal checks passed")


if __name__ == "__main__":
    main()
