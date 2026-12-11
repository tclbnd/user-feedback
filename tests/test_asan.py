#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "vlgparse_asan"
FIX = ROOT / "tests" / "fixtures"


def check(r):
    assert "AddressSanitizer" not in r.stderr, r.stderr
    assert "runtime error:" not in r.stderr, r.stderr


def main():
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    check(r)
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["ok"] is True and o["cycles"] == 20000 and o["mismatches"] == 0 and o["rules_caught"] == 6, o
    assert o["peak_rss_bytes"] <= 48 * 1024 * 1024, o

    for name in ("shift", "alu"):
        r = subprocess.run([str(BIN), "lint", str(FIX / (name + ".v"))],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        check(r)
        r = subprocess.run([str(BIN), "sim", str(FIX / (name + ".v")), str(FIX / (name + ".stim"))],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        check(r)

    bad = [
        ("module m(a, y); input a; output y; assign y = z; endmodule", "INVALID"),
        ("module m(a, y); input a; output reg y; always @(*) begin if (a) y = 1; end endmodule",
         "INFERRED_LATCH"),
        ("module m(a, y); input a; output y; wire u; wire v; assign u = v; assign v = u;"
         " assign y = u; endmodule", "COMB_LOOP"),
        ("module m(a, y); input a; output y; wire x; assign x = a; assign x = ~a; assign y = x;"
         " endmodule", "MULTI_DRIVER"),
    ]
    with tempfile.TemporaryDirectory(dir=str(ROOT)) as td:
        for i, (src, code) in enumerate(bad):
            p = Path(td) / ("bad%d.v" % i)
            p.write_text(src)
            r = subprocess.run([str(BIN), "lint", str(p)], cwd=str(ROOT),
                               capture_output=True, text=True, timeout=120)
            assert r.returncode == 1, (i, r.stdout, r.stderr)
            check(r)
            o = json.loads(r.stdout.strip().splitlines()[-1])
            assert o.get("error") == code, (i, o)

    print("asan tests passed")


if __name__ == "__main__":
    main()
