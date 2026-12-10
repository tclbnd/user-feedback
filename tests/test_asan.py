#!/usr/bin/env python3
"""ASan + UBSan stress and fuzz corruption test for tsgorilla."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "tsgorilla_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        inp = Path(td) / "in.txt"
        tsg = Path(td) / "out.tsg"
        lines = []
        for s in range(3):
            ts = 10000
            for i in range(2500):
                ts += 100 + (i % 7) - 3
                val = f"{(s * 10 + (i // 16) * 0.25):.6f}"
                lines.append(f"{s} {ts} {val}")
        inp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "encode", str(inp), str(tsg)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and "Sanitizer" not in r.stderr, (r.returncode, r.stderr)

        raw = bytearray(tsg.read_bytes())
        # Corrupt one byte inside block 1 and also truncate a copy
        raw[100] ^= 0x55
        corrupt = Path(td) / "corrupt.tsg"
        corrupt.write_bytes(bytes(raw))
        r2 = subprocess.run([str(BIN), "inspect", str(corrupt)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)
        info = json.loads(r2.stdout.strip().splitlines()[-1])
        assert info["corrupt_blocks"] >= 1 and info["valid_blocks"] >= 5, info

        trunc = Path(td) / "trunc.tsg"
        trunc.write_bytes(bytes(raw[:200]))
        r3 = subprocess.run([str(BIN), "inspect", str(trunc)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        assert "Sanitizer" not in r3.stderr, r3.stderr
    print("asan tests passed")


if __name__ == "__main__":
    main()
