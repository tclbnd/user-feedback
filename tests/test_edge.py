#!/usr/bin/env python3
"""Targeted edge-case tests for N287 (ssaprop)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ssaprop"


def call(*a):
    r = subprocess.run([str(BIN), *map(str, a)], capture_output=True, text=True, timeout=30)
    try:
        j = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        j = {"error": "NOJSON", "raw": r.stdout}
    return r.returncode, j


def main():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)

        # 1a. Genuine loop: phi merge on the back-edge, must stay equivalent.
        loop = td / "loop.ir"
        loop.write_text(
            "FUNC f %x\n"
            "BLOCK entry:\n"
            "  jmp head\n"
            "BLOCK head:\n"
            "  %i = phi entry:0 back:%n\n"
            "  %s = phi entry:0 back:%acc\n"
            "  %go = lt %i 7\n"
            "  br %go body out\n"
            "BLOCK body:\n"
            "  %n = add %i 1\n"
            "  %acc = add %s %i\n"
            "  store %acc %x\n"
            "  jmp back\n"
            "BLOCK back:\n"
            "  jmp head\n"
            "BLOCK out:\n"
            "  ret %s\n",
            encoding="utf-8",
        )
        out = td / "loop_opt.ir"
        rc, o = call("opt", loop, out)
        assert rc == 0 and o["ok"] is True, (rc, o)
        rc2, r1 = call("run", loop, "42")
        rc3, r2 = call("run", out, "42")
        assert rc2 == 0 and rc3 == 0 and r1["return"] == r2["return"] == 21, (r1, r2)
        assert r1["stores"] == r2["stores"] == 7, (r1, r2)
        assert r1["store_hash"] == r2["store_hash"], (r1, r2)

        # 1b. Loop whose entry condition is provably false: body is unreachable.
        loopt = td / "loopconst.ir"
        loopt.write_text(
            "FUNC f %x\n"
            "BLOCK entry:\n"
            "  jmp head\n"
            "BLOCK head:\n"
            "  %i = phi entry:0 back:0\n"
            "  %s = phi entry:5 back:9\n"
            "  %go = lt %i 0\n"
            "  br %go body out\n"
            "BLOCK body:\n"
            "  %n = add %i 1\n"
            "  store %n %x\n"
            "  jmp back\n"
            "BLOCK back:\n"
            "  jmp head\n"
            "BLOCK out:\n"
            "  ret %s\n",
            encoding="utf-8",
        )
        outc = td / "loopconst_opt.ir"
        rc, o = call("opt", loopt, outc)
        assert rc == 0 and o["ok"] is True, (rc, o)
        assert o["removed_blocks"] >= 2, o
        rc2, r1 = call("run", loopt, "42")
        rc3, r2 = call("run", outc, "42")
        assert rc2 == 0 and rc3 == 0 and r1["return"] == r2["return"] == 5, (r1, r2)
        assert r1["stores"] == r2["stores"] == 0, (r1, r2)

        # 2. Trap preservation: division by unknown divisor in a dead chain must
        #    still trap after optimization; non-trapping path must not.
        div = td / "div.ir"
        div.write_text(
            "FUNC f %x\n"
            "BLOCK entry:\n"
            "  %q = sdiv 100 %x\n"
            "  %dead = mul %q 0\n"
            "  ret 1\n",
            encoding="utf-8",
        )
        outd = td / "div_opt.ir"
        rc, o = call("opt", div, outd)
        assert rc == 0 and o["ok"], o
        rc1, a = call("run", div, "0")
        rc2, b = call("run", outd, "0")
        assert rc1 == 1 and rc2 == 1 and a["error"] == b["error"] == "TRAP", (a, b)
        rc1, a = call("run", div, "5")
        rc2, b = call("run", outd, "5")
        assert rc1 == 0 and rc2 == 0 and a["return"] == b["return"] == 1, (a, b)

        # 3. Safe constant divisor: dead division may be dropped.
        div2 = td / "div2.ir"
        div2.write_text(
            "FUNC f\n"
            "BLOCK entry:\n"
            "  %q = sdiv 100 5\n"
            "  %r = srem 100 5\n"
            "  %d = add %q %r\n"
            "  ret 3\n",
            encoding="utf-8",
        )
        outd2 = td / "div2_opt.ir"
        rc, o = call("opt", div2, outd2)
        assert rc == 0 and o["ok"], o
        rc, b = call("run", outd2)
        assert rc == 0 and b["return"] == 3, b

        # 4. Diamond phi merge with surviving runtime condition.
        dia = td / "dia.ir"
        dia.write_text(
            "FUNC f %x %y\n"
            "BLOCK entry:\n"
            "  %c = lt %x %y\n"
            "  br %c left right\n"
            "BLOCK left:\n"
            "  %a = add %x 1\n"
            "  jmp join\n"
            "BLOCK right:\n"
            "  %b = sub %y 2\n"
            "  jmp join\n"
            "BLOCK join:\n"
            "  %m = phi left:%a right:%b\n"
            "  store %m %x\n"
            "  ret %m\n",
            encoding="utf-8",
        )
        outdia = td / "dia_opt.ir"
        rc, o = call("opt", dia, outdia)
        assert rc == 0 and o["ok"], o
        for args in (["3", "9"], ["9", "3"], ["4", "4"]):
            rc1, a = call("run", dia, *args)
            rc2, b = call("run", outdia, *args)
            assert rc1 == 0 and rc2 == 0, (a, b)
            assert a["return"] == b["return"] and a["store_hash"] == b["store_hash"], (a, b)

        # 5. Ill-formed inputs must all be rejected with INVALID / exit 1.
        bads = {
            "no_func": "BLOCK b:\n  ret 0\n",
            "no_block": "FUNC f %x\n",
            "dup_def": "FUNC f %x\nBLOCK b:\n  %a = const 1\n  %a = const 2\n  ret %a\n",
            "undef": "FUNC f\nBLOCK b:\n  %a = add %u 1\n  ret %a\n",
            "unknown_target": "FUNC f\nBLOCK b:\n  jmp nowhere\n",
            "missing_term": "FUNC f\nBLOCK b:\n  %a = const 1\n",
            "mid_term": "FUNC f\nBLOCK b:\n  ret 0\n  %a = const 1\n",
            "phi_nonhead": "FUNC f\nBLOCK b:\n  %a = const 1\n  %p = phi b:1\n  ret %p\n",
            "phi_bad_label": "FUNC f %x\nBLOCK b:\n  %p = phi ghost:1\n  ret %p\n",
            "phi_pred_mismatch": "FUNC f %x\nBLOCK b:\n  br %x c d\nBLOCK c:\n  jmp e\nBLOCK d:\n  jmp e\nBLOCK e:\n  %p = phi c:1\n  ret %p\n",
            "bad_opcode": "FUNC f\nBLOCK b:\n  %a = frobnicate 1 2\n  ret %a\n",
        }
        for name, text in bads.items():
            p = td / f"{name}.ir"
            p.write_text(text, encoding="utf-8")
            rc, o = call("opt", p, td / f"{name}_o.ir")
            assert rc == 1 and o["error"] == "INVALID", (name, rc, o)
            rc, o = call("run", p)
            assert rc == 1 and o["error"] == "INVALID", (name, rc, o)

        # 6. Argument count/format errors.
        p = td / "args.ir"
        p.write_text("FUNC f %x\nBLOCK b:\n  ret %x\n", encoding="utf-8")
        for bad in ([], ["1", "2"], ["notanint"]):
            rc, o = call("run", p, *bad)
            assert rc == 1 and o["error"] == "INVALID", (bad, rc, o)

    print("test_edge ok")


if __name__ == "__main__":
    main()
