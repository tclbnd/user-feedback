#!/usr/bin/env python3
"""ASan/UBSan smoke tests for http2frame."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "http2frame_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        sc = td / "a.txt"
        hb = td / "a.h2bin"
        lines = ["SETTINGS 1 512"]
        for i in range(40):
            sid = 2 * i + 1
            lines.append(f"HEADERS {sid} 0 7 :method=GET;:path=/p/{i};x-k=val_{i:04d}")
            lines.append(f"DATA {sid} 1 2 data_{i:03d}")
        sc.write_text("\n".join(lines) + "\n", encoding="ascii")
        r1 = subprocess.run([str(BIN), "encode", str(sc), str(hb)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, r1.stderr
        r2 = subprocess.run([str(BIN), "parse", str(hb), "1,3,7"], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr, r2.stderr
        res = json.loads(r2.stdout.strip())
        assert res["streams"] == 40 and res["dyn_table_size"] <= 512
    print("test_asan: OK")


if __name__ == "__main__":
    main()
