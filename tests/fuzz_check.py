#!/usr/bin/env python3
"""Randomized semantic cross-check of bddsat against brute-force evaluation."""
import itertools
import json
import random
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bddsat"

BINOPS = {
    "AND": lambda a, b: a and b,
    "OR": lambda a, b: a or b,
    "XOR": lambda a, b: a != b,
    "IMP": lambda a, b: (not a) or b,
    "IFF": lambda a, b: a == b,
}


def run(script):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.bdd"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True,
                           text=True, timeout=120)
        return r.returncode, r.stdout, r.stderr


def evaluate(expr, assignment):
    kind = expr[0]
    if kind == "const":
        return bool(expr[1])
    if kind == "var":
        return bool(assignment[expr[1]])
    if kind == "not":
        return not evaluate(expr[1], assignment)
    if kind == "bin":
        return BINOPS[expr[1]](evaluate(expr[2], assignment),
                               evaluate(expr[3], assignment))
    if kind == "restrict":
        a = dict(assignment)
        a[expr[2]] = expr[3]
        return evaluate(expr[1], a)
    if kind == "exists":
        for val in (0, 1):
            a = dict(assignment)
            a[expr[2]] = val
            if evaluate(expr[1], a):
                return True
        return False
    if kind == "forall":
        for val in (0, 1):
            a = dict(assignment)
            a[expr[2]] = val
            if not evaluate(expr[1], a):
                return False
        return True
    if kind == "rename":
        mapping, nvars, body = expr[1], expr[2], expr[3]
        out = {v: assignment[mapping.get(v, v)] for v in range(nvars)}
        return evaluate(body, out)
    raise ValueError(kind)


def gen(nvars, depth, rng):
    if depth <= 0 or rng.random() < 0.18:
        if rng.random() < 0.2:
            return ("const", rng.randint(0, 1))
        return ("var", rng.randrange(nvars))
    choice = rng.random()
    if choice < 0.12:
        return ("not", gen(nvars, depth - 1, rng))
    if choice < 0.24:
        return ("restrict", gen(nvars, depth - 1, rng),
                rng.randrange(nvars), rng.randint(0, 1))
    if choice < 0.36:
        return ("exists", gen(nvars, depth - 1, rng), rng.randrange(nvars))
    if choice < 0.48:
        return ("forall", gen(nvars, depth - 1, rng), rng.randrange(nvars))
    return ("bin", rng.choice(list(BINOPS)), gen(nvars, depth - 1, rng),
            gen(nvars, depth - 1, rng))


def emit(expr, name, lines):
    kind = expr[0]
    if kind == "const":
        lines.append("CONST %s %d" % (name, expr[1]))
    elif kind == "var":
        lines.append("VAR %s %d" % (name, expr[1]))
    elif kind == "not":
        child = name + "c"
        emit(expr[1], child, lines)
        lines.append("NOT %s %s" % (name, child))
    elif kind == "bin":
        a, b = name + "a", name + "b"
        emit(expr[2], a, lines)
        emit(expr[3], b, lines)
        lines.append("APPLY %s %s %s %s" % (name, expr[1], a, b))
    elif kind == "restrict":
        child = name + "c"
        emit(expr[1], child, lines)
        lines.append("RESTRICT %s %s %d %d" % (name, child, expr[2], expr[3]))
    elif kind == "exists":
        child = name + "c"
        emit(expr[1], child, lines)
        lines.append("EXISTS %s %s %d" % (name, child, expr[2]))
    elif kind == "forall":
        child = name + "c"
        emit(expr[1], child, lines)
        lines.append("FORALL %s %s %d" % (name, child, expr[2]))
    elif kind == "rename":
        child = name + "c"
        emit(expr[3], child, lines)
        pairs = " ".join("%d:%d" % (k, v) for k, v in expr[1].items())
        lines.append(("RENAME %s %s %s" % (name, child, pairs)) if pairs
                     else ("RENAME %s %s 0:0" % (name, child)))
    else:
        raise ValueError(kind)


def encode_reach(nb, succ, inits):
    """Emit a script fragment encoding (succ, inits) as ``init``/``tr``.

    Current-state bits are variables 0..nb-1 and next-state bits are nb..2nb-1.
    """
    lines = ["VARS %d" % (2 * nb)]
    for i in range(nb):
        lines.append("VAR c%d %d" % (i, i))

    def stateTerm(s, prefix, var_prefix):
        lits = []
        for i in range(nb):
            if (s >> i) & 1:
                lits.append("%s%d" % (var_prefix, i))
            else:
                nn = "%snot%d" % (prefix, i)
                lines.append("NOT %s %s%d" % (nn, var_prefix, i))
                lits.append(nn)
        term = lits[0]
        for k, lit in enumerate(lits[1:]):
            nm = "%sand%d" % (prefix, k)
            lines.append("APPLY %s AND %s %s" % (nm, term, lit))
            term = nm
        return term

    branches = []
    for s in range(len(succ)):
        if not succ[s]:
            continue
        cur = stateTerm(s, "cur%d_" % s, "c")
        for t in succ[s]:
            lits = []
            for i in range(nb):
                nm = "nvl%d_%d_%d" % (s, t, i)
                if (t >> i) & 1:
                    lines.append("VAR %s %d" % (nm, nb + i))
                    lits.append(nm)
                else:
                    v = "nvf%d_%d_%d" % (s, t, i)
                    lines.append("VAR %s %d" % (v, nb + i))
                    nn = "nvn%d_%d_%d" % (s, t, i)
                    lines.append("NOT %s %s" % (nn, v))
                    lits.append(nn)
            nterm = lits[0]
            for k, lit in enumerate(lits[1:]):
                nm = "na%d_%d_%d" % (s, t, k)
                lines.append("APPLY %s AND %s %s" % (nm, nterm, lit))
                nterm = nm
            br = "br%d_%d" % (s, t)
            lines.append("APPLY %s AND %s %s" % (br, cur, nterm))
            branches.append(br)
    if branches:
        acc = branches[0]
        for k, br in enumerate(branches[1:]):
            nm = "tr_or%d" % k
            lines.append("APPLY %s OR %s %s" % (nm, acc, br))
            acc = nm
        lines.append("RENAME tr %s %s" % (
            acc, " ".join("%d:%d" % (nb + i, nb + i) for i in range(nb))))
    else:
        lines.append("CONST tr 0")

    iterms = [stateTerm(s, "init%d_" % s, "c") for s in inits]
    acc = iterms[0]
    for k, term in enumerate(iterms[1:]):
        nm = "init_or%d" % k
        lines.append("APPLY %s OR %s %s" % (nm, acc, term))
        acc = nm
    lines.append("RENAME init %s %s" % (
        acc, " ".join("%d:%d" % (nb + i, nb + i) for i in range(nb))))
    lines.append("REACH r init tr %s" % " ".join(
        "%d:%d" % (i, nb + i) for i in range(nb)))
    return lines


def main():
    rng = random.Random(20241211)
    for trial in range(80):
        nvars = rng.randint(1, 6)
        e1 = gen(nvars, 5, rng)
        e2 = gen(nvars, 5, rng)
        lines = ["VARS %d" % nvars]
        emit(e1, "f1", lines)
        emit(e2, "f2", lines)
        lines.append("EQUIV f1 f2")
        lines.append("SATCOUNT f1")
        lines.append("SATCOUNT f2")
        k = rng.randint(nvars, 8)
        lines.append("SATCOUNT f1 %d" % k)
        rc, out, err = run("\n".join(lines) + "\n")
        assert rc == 0, (trial, rc, out, err, "\n".join(lines))
        outs = [json.loads(x) for x in out.strip().splitlines()]
        truth1 = truth2 = 0
        equal = True
        for bits in itertools.product((0, 1), repeat=nvars):
            a = {i: bits[i] for i in range(nvars)}
            v1 = evaluate(e1, a)
            v2 = evaluate(e2, a)
            truth1 += v1
            truth2 += v2
            if v1 != v2:
                equal = False
        assert outs[0]["equal"] == equal, (trial, e1, e2)
        assert int(outs[1]["count"]) == truth1, (trial, outs[1], truth1)
        assert int(outs[2]["count"]) == truth2, (trial, outs[2], truth2)
        assert int(outs[3]["count"]) == truth1 * (2 ** (k - nvars)), trial

    # RENAME with general, non-monotone / non-injective simultaneous maps.
    for seed, nvars, mapping in [
        ("and", 4, {0: 3, 1: 0, 2: 1, 3: 2}),
        ("xor", 4, {0: 2, 2: 0}),
        ("swap", 5, {0: 4, 4: 0, 1: 1, 2: 3}),
        ("collapse", 3, {0: 1, 1: 1}),
    ]:
        rng = random.Random(seed)
        e = gen(nvars, 4, rng)
        lines = ["VARS %d" % nvars]
        emit(e, "f", lines)
        pairs = " ".join("%d:%d" % (a, b) for a, b in mapping.items())
        lines.append("RENAME g f %s" % pairs)
        lines.append("SATCOUNT g")
        encoded = ("rename", mapping, nvars, e)
        rc, out, err = run("\n".join(lines) + "\n")
        assert rc == 0, (seed, rc, out, err)
        outs = [json.loads(x) for x in out.strip().splitlines()]
        truth = 0
        for bits in itertools.product((0, 1), repeat=nvars):
            a = {i: bits[i] for i in range(nvars)}
            truth += evaluate(encoded, a)
        assert int(outs[0]["count"]) == truth, (seed, outs[0], truth)

    # REACH on a tiny explicit FSM compared with graph exploration.
    lines = ["VARS 6", "VAR c0 0", "VAR c1 1", "VAR c2 2",
             "VAR n0 3", "VAR n1 4", "VAR n2 5",
             "NOT m0 c0",
             "APPLY e0 IFF n0 m0", "APPLY e1 IFF n1 c0", "APPLY e2 IFF n2 m0",
             "APPLY q0 AND e0 e1", "APPLY tr AND q0 e2",
             "APPLY init IFF c0 c0",
             "REACH r init tr 0:3 1:4 2:5",
             "SATCOUNT r 3"]
    rc, out, err = run("\n".join(lines) + "\n")
    assert rc == 0, (rc, out, err)
    counts = [json.loads(x) for x in out.strip().splitlines()]
    reach = set(range(8))
    changed = True
    while changed:
        changed = False
        for s in list(reach):
            s0 = s & 1
            nxt = ((1 - s0) << 0) | (s0 << 1) | ((1 - s0) << 2)
            if nxt not in reach:
                reach.add(nxt)
                changed = True
    assert counts[-1]["count"] == str(len(reach)), (counts[-1], len(reach))

    # Randomized REACH: a nondeterministic relation over n states, encoded one
    # bit per state bit, then compared against explicit BFS.
    rng = random.Random(777)
    for trial in range(15):
        nb = rng.randint(1, 4)
        nst = 1 << nb
        succ = {s: [t for t in range(nst) if rng.random() < 0.4]
                for s in range(nst)}
        inits = [s for s in range(nst) if rng.random() < 0.4] or [0]
        lines = encode_reach(nb, succ, inits)
        lines.append("SATCOUNT r %d" % nb)
        rc, out, err = run("\n".join(lines) + "\n")
        assert rc == 0, (trial, rc, out, err, "\n".join(lines))
        got = json.loads(out.strip().splitlines()[-1])
        seen = set(inits)
        stack = list(inits)
        while stack:
            s = stack.pop()
            for t in succ[s]:
                if t not in seen:
                    seen.add(t)
                    stack.append(t)
        assert int(got["count"]) == len(seen), (trial, got, len(seen))

    print("fuzz_check ok")


if __name__ == "__main__":
    main()

