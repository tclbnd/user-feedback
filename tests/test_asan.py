#!/usr/bin/env python3
"""ASan/UBSan verification for N287 (ssaprop)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ssaprop_asan"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        ir = td / "edge.ir"
        opt_ir = td / "edge_opt.ir"
        # Exercises INT64_MIN / -1 and overflow wraparound with zero UB!
        ir.write_text(
            "FUNC edge %x\n"
            "BLOCK entry:\n"
            "  %minv = const -9223372036854775808\n"
            "  %q = sdiv %minv -1\n"
            "  %r = srem %minv -1\n"
            "  %w = sub %minv 1\n"
            "  %z = xor %x %x\n"
            "  %ans = add %q %r\n"
            "  %ans2 = add %ans %z\n"
            "  ret %ans2\n",
            encoding="utf-8",
        )
        r1 = subprocess.run([str(BIN), "opt", str(ir), str(opt_ir)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0 and "Sanitizer" not in r1.stderr, (r1.returncode, r1.stderr)
        r2 = subprocess.run([str(BIN), "run", str(opt_ir), "123"], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0 and "Sanitizer" not in r2.stderr, (r2.returncode, r2.stderr)
        assert json.loads(r2.stdout.strip())["return"] == -9223372036854775808

    rb = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=60)
    assert rb.returncode == 0 and "Sanitizer" not in rb.stderr, (rb.returncode, rb.stderr)
    bo = json.loads(rb.stdout.strip().splitlines()[-1])
    assert bo["ok"] is True and bo["equiv_checks"] == 180
    print("test_asan ok")


if __name__ == "__main__":
    main()
