#!/usr/bin/env python3
"""Basic functional tests for N287 (ssaprop)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ssaprop"


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        ir = td / "basic.ir"
        opt_ir = td / "basic_opt.ir"
        ir.write_text(
            "FUNC demo %x\n"
            "BLOCK entry:\n"
            "  %a = const 10\n"
            "  %b = const 20\n"
            "  %c = add %a %b\n"
            "  %cond = eq %c 30\n"
            "  br %cond live dead\n"
            "BLOCK dead:\n"
            "  %bad = mul %x 999\n"
            "  store 1 %bad\n"
            "  ret %bad\n"
            "BLOCK live:\n"
            "  %z = mul %x 0\n"
            "  %res = add %c %z\n"
            "  store 2 %res\n"
            "  ret %res\n",
            encoding="utf-8",
        )
        r_opt = subprocess.run([str(BIN), "opt", str(ir), str(opt_ir)], capture_output=True, text=True, timeout=20)
        assert r_opt.returncode == 0, (r_opt.returncode, r_opt.stdout, r_opt.stderr)
        oo = json.loads(r_opt.stdout.strip())
        assert oo["ok"] is True and oo["removed_blocks"] == 1

        r1 = subprocess.run([str(BIN), "run", str(ir), "42"], capture_output=True, text=True, timeout=20)
        r2 = subprocess.run([str(BIN), "run", str(opt_ir), "42"], capture_output=True, text=True, timeout=20)
        assert r1.returncode == 0 and r2.returncode == 0
        o1, o2 = json.loads(r1.stdout.strip()), json.loads(r2.stdout.strip())
        assert o1["return"] == 30 and o2["return"] == 30
        assert o1["stores"] == o2["stores"] == 1 and o1["store_hash"] == o2["store_hash"]

        # Invalid IR
        bad = td / "bad.ir"
        bad.write_text("FUNC f\nBLOCK b:\n  %x = add %undef 1\n  ret %x\n", encoding="utf-8")
        rb = subprocess.run([str(BIN), "opt", str(bad), str(td / "o.ir")], capture_output=True, text=True, timeout=20)
        assert rb.returncode == 1 and json.loads(rb.stdout.strip())["error"] == "INVALID"

    print("test_basic ok")


if __name__ == "__main__":
    main()
