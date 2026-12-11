#!/usr/bin/env python3
"""Randomized equivalence fuzzing: optimize then compare run results."""
import json, random, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "ssaprop"


def gen(seed):
    r = random.Random(seed)
    variants = r.randint(0, 2)
    nblocks = r.randint(2, 5)
    names = [f"b{i}" for i in range(nblocks)]
    out = ["FUNC f %x %y", f"BLOCK {names[0]}:"]
    defined = ["x", "y"]
    regs = ["%x", "%y"]
    counter = [0]

    def val():
        if regs and r.random() < 0.6:
            return r.choice(regs)
        return str(r.randint(-1000, 1000))

    def cval():
        return str(r.randint(-1000, 1000))

    def newreg(tag):
        counter[0] += 1
        v = f"%{tag}{counter[0]}"
        defined.append(v[1:])
        return v

    def body(prefix, n, allow_store, local_only=True):
        for _ in range(n):
            d = newreg(prefix)
            op = r.choice(ops)
            lhs = (cval() if local_only and r.random() < 0.4 else val())
            rhs = (cval() if local_only and r.random() < 0.4 else val())
            out.append(f"  {d} = {op} {lhs} {rhs}")
            regs.append(d)
        if allow_store and r.random() < 0.4:
            out.append(f"  store {val()} {val()}")

    ops = ["add", "sub", "mul", "and", "or", "xor", "eq", "ne",
           "lt", "le", "gt", "ge", "sdiv", "srem"]

    if variants == 0 and nblocks >= 4:
        # Diamond: entry -> (left | right) -> join, join lists both preds.
        left, right, join = names[1], names[2], names[min(3, nblocks - 1)]
        body("e", r.randint(1, 4), False, local_only=True)
        entry_regs = ["%x", "%y"]  # only entry-dominating values may cross branches
        out.append(f"  br {val()} {left} {right}")
        out.append(f"BLOCK {left}:")
        regs[:] = entry_regs
        body("l", r.randint(1, 4), True, local_only=True)
        out.append(f"  jmp {join}")
        out.append(f"BLOCK {right}:")
        regs[:] = entry_regs
        body("r", r.randint(1, 4), True, local_only=True)
        out.append(f"  jmp {join}")
        out.append(f"BLOCK {join}:")
        d = newreg("p")
        out.append(f"  {d} = phi {left}:{cval()} {right}:{cval()}")
        regs = ["%x", "%y", d]
        body("z", r.randint(1, 3), True)
        out.append(f"  store {val()} {val()}")
        out.append(f"  ret {val()}")
        return "\n".join(out) + "\n"

    # Linear chain: each block branches to the next or the final return block.
    body("e", r.randint(1, 4), False, local_only=True)
    final_preds = []
    if nblocks >= 3:
        out.append(f"  br {val()} {names[1]} {names[nblocks - 1]}")
        final_preds.append(names[0])
    else:
        out.append(f"  jmp {names[nblocks - 1]}")
        final_preds.append(names[0])
    for i in range(1, nblocks - 1):
        out.append(f"BLOCK {names[i]}:")
        regs[:] = ["%x", "%y"]
        body("m", r.randint(1, 4), True, local_only=True)
        if i + 1 < nblocks - 1 and r.random() < 0.5:
            out.append(f"  br {val()} {names[i + 1]} {names[nblocks - 1]}")
            final_preds.append(names[i])
        else:
            out.append(f"  jmp {names[i + 1] if i + 1 < nblocks - 1 else names[nblocks - 1]}")
            if i + 1 == nblocks - 1:
                final_preds.append(names[i])
    out.append(f"BLOCK {names[-1]}:")
    regs[:] = ["%x", "%y"]
    if final_preds:
        d = newreg("p")
        entries = " ".join(f"{p}:{cval()}" for p in final_preds)
        out.append(f"  {d} = phi {entries}")
        regs.append(d)
    body("z", r.randint(1, 3), True, local_only=True)
    out.append(f"  store {val()} {val()}")
    out.append(f"  ret {val()}")
    return "\n".join(out) + "\n"


def mutate(src, r):
    """Apply one random text mutation to an IR program."""
    lines = src.splitlines()
    kinds = ["truncate", "dup", "junk", "swap", "drop_block"]
    kind = r.choice(kinds)
    if kind == "truncate" and len(lines) > 1:
        lines = lines[:r.randint(1, len(lines) - 1)]
    elif kind == "dup" and len(lines) > 1:
        idx = r.randrange(len(lines))
        lines.insert(idx, lines[idx])
    elif kind == "junk":
        idx = r.randrange(len(lines) + 1)
        lines.insert(idx, r.choice(["  %zz = add %qq 1", "  br nowhere a b",
                                    "  ret", "  %a = frobnicate 1 2", "  jmp"]))
    elif kind == "swap" and len(lines) > 2:
        i, j = r.randrange(len(lines)), r.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
    elif kind == "drop_block" and len(lines) > 3:
        idx = r.randrange(len(lines))
        lines.pop(idx)
    return "\n".join(lines) + "\n"


def main():
    tmp = Path(__file__).resolve().parent.parent / ".fuzz"
    tmp.mkdir(exist_ok=True)
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    if len(sys.argv) > 2:
        raw = gen(int(sys.argv[2]))
        lines = [ln for ln in raw.splitlines() if "xcrun_db" not in ln and ln.strip()]
        print("\n".join(lines))
        return 0
    bad = 0
    mut = random.Random(99)
    for s in range(n):
        # Alternate between valid-program equivalence and malformed rejection.
        if s % 2 == 1:
            src = mutate(gen(s), mut)
            ir = tmp / "m.ir"
            ir.write_text(src, encoding="utf-8")
            o = subprocess.run([str(BIN), "opt", str(ir), str(tmp / "mo.ir")],
                               capture_output=True, text=True, timeout=20)
            if o.returncode not in (0, 1):
                bad += 1
                print("MUTATE CRASH seed", s, o.returncode, o.stderr); print(src)
                return 1
            try:
                j = json.loads(o.stdout.strip().splitlines()[-1])
            except Exception:
                bad += 1
                print("MUTATE NOJSON seed", s, o.stdout, o.stderr); print(src)
                return 1
            if o.returncode == 1 and j.get("error") != "INVALID":
                bad += 1
                print("MUTATE BAD ERROR seed", s, j); print(src)
                return 1
            continue
        src = gen(s)
        ir = tmp / "a.ir"
        oir = tmp / "b.ir"
        ir.write_text(src, encoding="utf-8")
        o = subprocess.run([str(BIN), "opt", str(ir), str(oir)], capture_output=True, text=True)
        if o.returncode != 0:
            bad += 1
            print("OPT FAIL seed", s, o.stdout, o.stderr); print(src); continue
        for args in ([0, 0], [7, -3], [123456789, 42]):
            r1 = subprocess.run([str(BIN), "run", str(ir), *map(str, args)], capture_output=True, text=True)
            r2 = subprocess.run([str(BIN), "run", str(oir), *map(str, args)], capture_output=True, text=True)
            j1 = json.loads(r1.stdout); j2 = json.loads(r2.stdout)
            key = lambda j: (j.get("ok"), j.get("return"), j.get("stores"),
                             j.get("store_hash"), j.get("error"))
            if key(j1) != key(j2):
                bad += 1
                print("EQUIV FAIL seed", s, args, j1, j2); print(src)
                return 1
    print("fuzz ok", n, "seeds, bad =", bad)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
