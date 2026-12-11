#!/usr/bin/env python3
"""Independent certificate battery for lpdual (N284).

Uses its OWN parser and a from-scratch implementation of the README math
(tolerance checks plus a STRICT literal reading of the d* / Farkas formulas).
Drives the compiled CLI on hand-written and generated models. Not wired into
`make test`; used for independent audit during development.
"""
import json
import math
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else ROOT / "lpdual"
PRIV = "/private/tmp/zq-single-pilot-86cbdx41/N284/tmp"
if os.path.isdir("/private/tmp/zq-single-pilot-86cbdx41/N284"):
    os.makedirs(PRIV, exist_ok=True)
    tempfile.tempdir = PRIV

TOL = 1e-6
GAP_REL = 1e-5
COMPAT = 1e-7
FARKAS_BAR = 1e-6
BUCK = 1e-9

failures = []
strict_lit_fail = []
passed = 0


# ---------------------------------------------------------------- parsing
def pb(s):
    t = s.lower()
    if t in ("-inf", "-infinity"):
        return -math.inf
    if t in ("inf", "+inf", "infinity", "+infinity"):
        return math.inf
    return float(s)


def parse_model(text):
    rows = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            rows.append(line.split())
    assert rows[0][0] == "DIMS", "first line must be DIMS"
    n, m = int(rows[0][1]), int(rows[0][2])
    md = dict(n=n, m=m, c=[0.0] * n, lb=[0.0] * n, ub=[math.inf] * n,
              op=[None] * m, rhs=[0.0] * m, A=[[0.0] * n for _ in range(m)])
    for t in rows[1:]:
        kw = t[0]
        if kw == "OBJ":
            md["c"] = [float(x) for x in t[1:]]
        elif kw == "BOUNDS":
            j = int(t[1])
            md["lb"][j] = pb(t[2])
            md["ub"][j] = pb(t[3])
        elif kw == "CON":
            i = int(t[1])
            md["op"][i] = t[2]
            md["rhs"][i] = float(t[3])
            for item in t[4:]:
                v, co = item.split(":")
                md["A"][i][int(v)] += float(co)
    return md


def col(md, j, y):
    return sum(md["A"][i][j] * y[i] for i in range(md["m"]))


def row(md, i, x):
    return sum(md["A"][i][j] * x[j] for j in range(md["n"]))


# ------------------------------------------------------------- verification
def check_optimal(md, out, strict):
    errs = []
    n, m = md["n"], md["m"]
    x, y = out.get("x"), out.get("y")
    if not isinstance(x, list) or len(x) != n:
        return ["x dimension"]
    if not isinstance(y, list) or len(y) != m:
        return ["y dimension"]
    for i in range(m):
        d = row(md, i, x) - md["rhs"][i]
        op = md["op"][i]
        if op == "<=" and d > TOL:
            errs.append(f"row {i} <= violation {d}")
        if op == ">=" and d < -TOL:
            errs.append(f"row {i} >= violation {d}")
        if op == "=" and abs(d) > TOL:
            errs.append(f"row {i} = violation {d}")
    for j in range(n):
        if not math.isinf(md["lb"][j]) and x[j] < md["lb"][j] - TOL:
            errs.append(f"lb {j} violation")
        if not math.isinf(md["ub"][j]) and x[j] > md["ub"][j] + TOL:
            errs.append(f"ub {j} violation")
    for i in range(m):
        if md["op"][i] == "<=" and y[i] > TOL:
            errs.append(f"y {i} sign <= {y[i]}")
        if md["op"][i] == ">=" and y[i] < -TOL:
            errs.append(f"y {i} sign >= {y[i]}")
    r = [md["c"][j] - col(md, j, y) for j in range(n)]
    for j in range(n):
        low_inf = math.isinf(md["lb"][j]) and md["lb"][j] < 0
        up_inf = math.isinf(md["ub"][j]) and md["ub"][j] > 0
        if low_inf and r[j] > TOL:
            errs.append(f"r[{j}]={r[j]} > tol at -inf lb")
        if up_inf and r[j] < -TOL:
            errs.append(f"r[{j}]={r[j]} < -tol at +inf ub")

    def dstar(eps):
        d = sum(md["rhs"][i] * y[i] for i in range(m))
        for j in range(n):
            if r[j] > eps:
                d += r[j] * md["lb"][j]
            elif r[j] < -eps:
                d += r[j] * md["ub"][j]
        return d

    cx = sum(md["c"][j] * x[j] for j in range(n))
    d_eps = dstar(BUCK)
    if abs(cx - d_eps) > GAP_REL * (1 + abs(cx)):
        errs.append(f"gap eps cx={cx} d={d_eps}")
    if abs(out.get("objective", cx) - cx) > 1e-7 * (1 + abs(cx)):
        errs.append("objective field mismatch")
    if abs(out.get("dual_objective", d_eps) - d_eps) > 1e-7 * (1 + abs(d_eps)):
        errs.append("dual_objective field mismatch")
    d_lit = dstar(0.0)
    if strict:
        if not math.isfinite(d_lit):
            errs.append(f"STRICT literal d* non-finite ({d_lit}); r={r}")
        elif abs(cx - d_lit) > GAP_REL * (1 + abs(cx)):
            errs.append(f"STRICT literal gap cx={cx} dlit={d_lit}")
    return errs


def check_infeasible(md, out, strict):
    errs = []
    m, n = md["m"], md["n"]
    y = out.get("farkas_y")
    if not isinstance(y, list) or len(y) != m:
        return ["farkas dimension"]
    for i in range(m):
        if md["op"][i] == "<=" and y[i] > TOL:
            errs.append(f"farkas y {i} sign <= {y[i]}")
        if md["op"][i] == ">=" and y[i] < -TOL:
            errs.append(f"farkas y {i} sign >= {y[i]}")
    s = [col(md, j, y) for j in range(n)]
    for j in range(n):
        low_inf = math.isinf(md["lb"][j]) and md["lb"][j] < 0
        up_inf = math.isinf(md["ub"][j]) and md["ub"][j] > 0
        if s[j] > COMPAT and up_inf:
            errs.append(f"farkas s[{j}]={s[j]}>compat with inf ub")
        if s[j] < -COMPAT and low_inf:
            errs.append(f"farkas s[{j}]={s[j]}< -compat with inf lb")

    def score(eps):
        v = sum(md["rhs"][i] * y[i] for i in range(m))
        for j in range(n):
            if s[j] > eps:
                v -= s[j] * md["ub"][j]
            elif s[j] < -eps:
                v -= s[j] * md["lb"][j]
        return v

    margin = score(BUCK)
    if not margin > FARKAS_BAR:
        errs.append(f"farkas margin weak {margin}")
    lit = score(0.0)
    if strict:
        if not math.isfinite(lit):
            errs.append(f"STRICT literal farkas score non-finite ({lit}) s={s}")
        elif not lit > FARKAS_BAR:
            errs.append(f"STRICT literal farkas weak {lit}")
    return errs


def check_unbounded(md, out, strict):
    errs = []
    n, m = md["n"], md["m"]
    x, d = out.get("x"), out.get("ray")
    if not isinstance(x, list) or len(x) != n:
        return ["x dimension"]
    if not isinstance(d, list) or len(d) != n:
        return ["ray dimension"]
    # start point feasibility (reuse primal checks inline)
    for i in range(m):
        v = row(md, i, x) - md["rhs"][i]
        if md["op"][i] == "<=" and v > TOL:
            errs.append(f"start row {i} <= {v}")
        if md["op"][i] == ">=" and v < -TOL:
            errs.append(f"start row {i} >= {v}")
        if md["op"][i] == "=" and abs(v) > TOL:
            errs.append(f"start row {i} = {v}")
    for j in range(n):
        if not math.isinf(md["lb"][j]) and x[j] < md["lb"][j] - TOL:
            errs.append(f"start lb {j}")
        if not math.isinf(md["ub"][j]) and x[j] > md["ub"][j] + TOL:
            errs.append(f"start ub {j}")
    for i in range(m):
        hd = row(md, i, d)
        if md["op"][i] == "<=" and hd > TOL:
            errs.append(f"ray row {i} <= {hd}")
        if md["op"][i] == ">=" and hd < -TOL:
            errs.append(f"ray row {i} >= {hd}")
        if md["op"][i] == "=" and abs(hd) > TOL:
            errs.append(f"ray row {i} = {hd}")
    for j in range(n):
        if not math.isinf(md["ub"][j]) and d[j] > TOL:
            errs.append(f"ray ub dir {j}={d[j]}")
        if not math.isinf(md["lb"][j]) and d[j] < -TOL:
            errs.append(f"ray lb dir {j}={d[j]}")
    cd = sum(md["c"][j] * d[j] for j in range(n))
    if not cd < -TOL:
        errs.append(f"ray descent {cd}")
    return errs


# ---------------------------------------------------------------- running
def run_text(text):
    with tempfile.TemporaryDirectory(dir=tempfile.gettempdir()) as td:
        p = Path(td) / "m.lp"
        p.write_text(text, encoding="utf-8")
        r = subprocess.run([str(BIN), "solve", str(p)],
                           capture_output=True, text=True, timeout=30)
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else None
    except Exception:
        out = None
    return r.returncode, out, r.stderr


def check_case(name, text, expected, strict=True):
    global passed
    rc, out, err = run_text(text)
    if expected == "INVALID":
        if rc != 1 or not out or out.get("ok") is not False or out.get("error") != "INVALID":
            failures.append(f"[{name}] expected INVALID rc=1 json, got rc={rc} out={out} err={err[:200]}")
        else:
            passed += 1
        return
    if rc != 0 or not out or out.get("ok") is not True:
        failures.append(f"[{name}] rc={rc} out={str(out)[:300]} err={err[:200]}")
        return
    status = out.get("status")
    if status != expected:
        failures.append(f"[{name}] status {status} != expected {expected} out={json.dumps(out)[:400]}")
        return
    md = parse_model(text)
    if status == "OPTIMAL":
        errs = check_optimal(md, out, strict)
    elif status == "INFEASIBLE":
        errs = check_infeasible(md, out, strict)
    else:
        errs = check_unbounded(md, out, strict)
    hard = [e for e in errs if "STRICT literal" not in e]
    lit = [e for e in errs if "STRICT literal" in e]
    if hard:
        failures.append(f"[{name}] {status} cert errors: {'; '.join(errs)[:600]}")
    elif lit:
        strict_lit_fail.append(f"[{name}] {'; '.join(lit)[:400]}")
        passed += 1
    else:
        passed += 1


# ------------------------------------------------------------- generators
def w_model(n, m, c, lbs, ubs, ops, rhs, terms):
    s = [f"DIMS {n} {m}", "OBJ " + " ".join(num(c[j]) for j in range(n))]
    for j in range(n):
        if lbs[j] != 0.0 or not math.isinf(ubs[j]):
            s.append(f"BOUNDS {j} {num(lbs[j])} {num(ubs[j])}")
    for i in range(m):
        body = f"CON {i} {ops[i]} {num(rhs[i])}"
        for j, a in terms[i]:
            body += f" {j}:{num(a)}"
        s.append(body)
    return "\n".join(s) + "\n"


def num(x):
    if math.isinf(x):
        return "-inf" if x < 0 else "inf"
    return repr(float(x))


def gen_box_opt(seed, free=False):
    r = random.Random(seed)
    n = r.randint(3, 8)
    m = r.randint(2, 7)
    c = [r.uniform(-9, 9) for _ in range(n)]
    lb, ub, x0 = [], [], []
    nfree = r.randint(1, 2) if free else 0
    m = max(m, 2 * nfree + r.randint(0, 2))  # room for the pinning pairs
    for j in range(n):
        if j < nfree:
            lb.append(-math.inf); ub.append(math.inf); x0.append(0.0)
        else:
            L = -r.uniform(0, 10) if r.random() < 0.6 else r.uniform(-2, 2)
            U = r.uniform(1, 14)
            U = max(U, L + r.uniform(1.0, 5.0))
            lb.append(L); ub.append(U)
            x0.append(r.uniform(L + 0.15 * (U - L), U - 0.15 * (U - L)))
    ops, rhs, terms = [], [], []
    row = 0
    # pin free variables with opposing constraint pairs
    for f in range(nfree):
        ops += ["<=", ">="]
        rhs += [4.0, -4.0]
        terms += [[(f, 1.0)], [(f, 1.0)]]
        row += 2
    while row < m:
        op = r.choice(["<=", ">=", "="])
        ts = [(j, r.uniform(-6, 6)) for j in range(nfree, n) if r.random() < 0.8]
        if not ts:
            ts = [(nfree if nfree < n else 0, 1.0)]
        ax0 = sum(a * x0[j] for j, a in ts)
        if op == "<=":
            b = ax0 + r.uniform(1, 5)
        elif op == ">=":
            b = ax0 - r.uniform(1, 5)
        else:
            b = ax0
        ops.append(op); rhs.append(b); terms.append(ts); row += 1
    return w_model(n, m, c, lb, ub, ops, rhs, terms)


def gen_resource(seed):
    r = random.Random(seed)
    n, m = r.randint(4, 9), r.randint(3, 7)
    c = [-r.uniform(1, 9) if r.random() < 0.85 else r.uniform(0.5, 2) for _ in range(n)]
    lb = [0.0] * n; ub = [math.inf] * n
    ops = ["<="] * m; rhs = [r.uniform(5, 40) for _ in range(m)]
    terms = []
    for i in range(m):
        ts = [(j, r.uniform(0.5, 9)) for j in range(n) if r.random() < 0.75]
        if not ts:
            ts = [(r.randrange(n), r.uniform(1, 5))]
        terms.append(ts)
    for j in range(n):
        if not any(j == jj and a > 0 for ts in terms for jj, a in ts):
            terms[0].append((j, r.uniform(1, 5)))
    return w_model(n, m, c, lb, ub, ops, rhs, terms)


def gen_degenerate(seed):
    r = random.Random(seed)
    n, m = r.randint(5, 8), r.randint(4, 7)
    c = [r.uniform(-5, 5) for _ in range(n)]
    lb = [0.0] * n; ub = [r.uniform(6, 20) for _ in range(n)]
    ops, rhs, terms = [], [], []
    for i in range(m):
        op = "=" if r.random() < 0.6 else r.choice(["<=", ">="])
        ts = [(j, r.uniform(-3, 3)) for j in range(n) if r.random() < 0.85]
        if not ts:
            ts = [(0, 1.0)]
        ops.append(op); rhs.append(0.0); terms.append(ts)
    return w_model(n, m, c, lb, ub, ops, rhs, terms)


def gen_infeasible(seed):
    r = random.Random(seed)
    fam = seed % 5
    n, m = r.randint(2, 5), r.randint(3, 5)
    c = [r.uniform(-3, 3) for _ in range(n)]
    lb = [0.0] * n; ub = [math.inf] * n
    ops, rhs, terms = [], [], []
    if fam == 0:
        a = r.uniform(1, 4); g = r.uniform(2, 6)
        ops += ["<=", ">="]; rhs += [a, a + g]; terms += [[(0, 1)], [(0, 1)]]
    elif fam == 1:
        p = r.uniform(-3, 3); g = r.uniform(2, 6)
        ops += ["=", "="]; rhs += [p, p + g]; terms += [[(0, 1)], [(0, 1)]]
    elif fam == 2:
        q = r.uniform(0, 5); g = r.uniform(1, 4)
        ops += ["=", "<="]; rhs += [q, q - g]; terms += [[(0, 1)], [(0, 1)]]
    elif fam == 3:
        A = r.uniform(1, 4); g = r.uniform(2, 6)
        ops += ["<=", ">="]; rhs += [A, A + g]
        terms += [[(0, 1), (1, 1)], [(0, 1), (1, 1)]]
    else:
        L = r.uniform(5, 9); w = r.uniform(1, 5); g = r.uniform(1, 4)
        lb[0] = L; ub[0] = L + w
        ops += ["<=", ">="]; rhs += [L - g, L + w + r.uniform(1, 3)]
        terms += [[(0, 1)], [(0, 1)]]
    for i in range(2, m):
        ts = [(j, r.uniform(0.5, 4)) for j in range(n) if r.random() < 0.6]
        if not ts:
            ts = [(0, 1.0)]
        ops.append("<="); rhs.append(r.uniform(6, 20)); terms.append(ts)
    return w_model(n, m, c, lb, ub, ops, rhs, terms)


def gen_unbounded(seed):
    r = random.Random(seed)
    n, m = r.randint(2, 4), r.randint(1, 3)
    jd = r.randrange(n); kind = seed % 3
    c = [r.uniform(-2, 2) for _ in range(n)]
    lb = [0.0] * n; ub = [math.inf] * n
    s = 1.0; xd = 0.0
    if kind == 1:
        lb[jd] = -math.inf; ub[jd] = 10.0; s = -1.0; xd = 10.0
    elif kind == 2:
        lb[jd] = -math.inf; ub[jd] = math.inf; s = r.choice([-1, 1])
    K = r.uniform(1.5, 5.0)
    c[jd] = -s * K
    x0 = [r.uniform(0, 4) for _ in range(n)]
    x0[jd] = xd
    for j in range(n):
        if j != jd and r.random() < 0.5:
            ub[j] = x0[j] + r.uniform(2, 8)
    ops, rhs, terms = [], [], []
    for i in range(m):
        op = r.choice(["<=", ">=", "="]) if i else ["<=", ">=", "="][seed % 3]
        ts = [(j, r.uniform(-3, 3)) for j in range(n) if j != jd and r.random() < 0.8]
        ad = 0.0
        if op == "<=":
            ad = -s * r.uniform(0.5, 4)
        elif op == ">=":
            ad = s * r.uniform(0.5, 4)
        if op != "=":
            ts.append((jd, ad))
        ax0 = sum(a * x0[j] for j, a in ts)
        if op == "<=":
            b = ax0 + r.uniform(1, 6)
        elif op == ">=":
            b = ax0 - r.uniform(1, 6)
        else:
            b = ax0
        ops.append(op); rhs.append(b); terms.append(ts)
    return w_model(n, m, c, lb, ub, ops, rhs, terms)


BASIC_1 = """
DIMS 2 2
OBJ -3 -2
CON 0 <= 4 0:1 1:1
CON 1 <= 5 0:2 1:1
"""
BASIC_2 = """
DIMS 2 2
OBJ 1 1
CON 0 <= 2 0:1 1:1
CON 1 >= 5 0:1 1:1
"""
BASIC_3 = """
DIMS 2 1
OBJ -1 -2
CON 0 <= 5 0:1 1:-1
"""
BEALE = """DIMS 7 3
OBJ -0.75 20 -0.5 6 0 0 0
CON 0 = 0 0:0.25 1:-8 2:-1 3:9 4:1
CON 1 = 0 0:0.5 1:-12 2:-0.5 3:3 5:1
CON 2 = 1 2:1 6:1
"""

INVALID_TEXTS = [
    ("missing dims", "OBJ 1\n"),
    ("bad keyword", "DIMS 1 0\nOBJ 1\nFOO 1\n"),
    ("nan obj", "DIMS 2 1\nOBJ 1 nan\nCON 0 <= 1 0:1\n"),
    ("inf coeff", "DIMS 1 1\nOBJ 1\nCON 0 <= 1 0:inf\n"),
    ("lb>ub", "DIMS 1 0\nOBJ 1\nBOUNDS 0 5 2\n"),
    ("dup bounds", "DIMS 1 0\nOBJ 1\nBOUNDS 0 0 5\nBOUNDS 0 1 5\n"),
    ("index oob var", "DIMS 2 1\nOBJ 1 1\nCON 0 <= 1 5:1\n"),
    ("index oob con", "DIMS 2 2\nOBJ 1 1\nCON 1 <= 1 0:1\n"),
    ("dup con", "DIMS 2 1\nOBJ 1 1\nCON 0 <= 1 0:1\nCON 0 <= 2 0:1\n"),
    ("missing con", "DIMS 2 2\nOBJ 1 1\nCON 0 <= 1 0:1\n"),
    ("bad op", "DIMS 1 1\nOBJ 1\nCON 0 ~ 1 0:1\n"),
    ("bad rhs", "DIMS 1 1\nOBJ 1\nCON 0 <= abc 0:1\n"),
    ("extra obj tokens", "DIMS 2 0\nOBJ 1 2 3\n"),
    ("dims zero vars", "DIMS 0 0\nOBJ\n"),
    ("garbage number", "DIMS 1 0\nOBJ 1e\n"),
    ("bad item", "DIMS 1 1\nOBJ 1\nCON 0 <= 1 0\n"),
]

EDGE_CASES = [
    ("n1m0 pos c", "DIMS 1 0\nOBJ 2\n", "OPTIMAL"),
    ("n1m0 neg c", "DIMS 1 0\nOBJ -2\n", "UNBOUNDED"),
    ("n1m0 zero c box", "DIMS 1 0\nOBJ 0\nBOUNDS 0 -3 7\n", "OPTIMAL"),
    ("fixed var", "DIMS 1 0\nOBJ -5\nBOUNDS 0 3 3\n", "OPTIMAL"),
    ("neg lb only opt", "DIMS 1 1\nOBJ -1\nBOUNDS 0 -100 inf\nCON 0 <= 5 0:1\n", "OPTIMAL"),
    ("upper only floor", "DIMS 1 1\nOBJ 1\nBOUNDS 0 -inf 10\nCON 0 >= -3 0:1\n", "OPTIMAL"),
    ("free var c0", "DIMS 1 0\nOBJ 0\nBOUNDS 0 -inf inf\n", "OPTIMAL"),
    ("free var nonzero", "DIMS 1 0\nOBJ 2\nBOUNDS 0 -inf inf\n", "UNBOUNDED"),
    ("negative rhs le", "DIMS 1 1\nOBJ 1\nCON 0 <= -5 0:1\n", "INFEASIBLE"),
    ("eq negative rhs vs default lb0", "DIMS 1 1\nOBJ 1\nCON 0 = -2 0:1\n", "INFEASIBLE"),
    ("eq negative rhs with neg lb", "DIMS 1 1\nOBJ 1\nBOUNDS 0 -10 10\nCON 0 = -2 0:1\n", "OPTIMAL"),
    ("negative rhs le with neg lb", "DIMS 1 1\nOBJ 1\nBOUNDS 0 -10 10\nCON 0 <= -5 0:1\n", "OPTIMAL"),
    ("all zero con", "DIMS 2 2\nOBJ -1 -1\nCON 0 = 0\nCON 1 <= 0 0:1 1:1\n", "OPTIMAL"),
]


def run_scale():
    import time
    r = random.Random(99)
    t0 = time.time()
    ncase = 0
    # Large box-constrained mixed models built around a feasible point.
    for i in range(12):
        n = r.randint(25, 70)
        m = r.randint(20, 55)
        c = [r.uniform(-10, 10) for _ in range(n)]
        lb, ub, x0 = [], [], []
        for j in range(n):
            L = -r.uniform(0, 12)
            U = r.uniform(2, 20)
            lb.append(L); ub.append(U)
            x0.append(r.uniform(L + 0.2 * (U - L), U - 0.2 * (U - L)))
        ops, rhs, terms = [], [], []
        for _ in range(m):
            op = r.choice(["<=", ">=", "="])
            ts = [(j, r.uniform(-6, 6)) for j in range(n) if r.random() < 0.5]
            if not ts:
                ts = [(r.randrange(n), 1.0)]
            ax0 = sum(a * x0[j] for j, a in ts)
            if op == "<=":
                b = ax0 + r.uniform(1, 6)
            elif op == ">=":
                b = ax0 - r.uniform(1, 6)
            else:
                b = ax0
            ops.append(op); rhs.append(b); terms.append(ts)
        text = w_model(n, m, c, lb, ub, ops, rhs, terms)
        rc, out, err = run_text(text)
        md = parse_model(text)
        errs = check_optimal(md, out or {}, True) if rc == 0 and out else ["no output"]
        if errs:
            print("SCALE FAIL box", i, n, m, errs[:5], err[:200])
            return 1
        ncase += 1
    # Large resource allocation.
    for i in range(6):
        n, m = r.randint(40, 90), r.randint(25, 60)
        c = [-r.uniform(1, 10) for _ in range(n)]
        lb = [0.0] * n; ub = [math.inf] * n
        ops = ["<="] * m; rhs = [r.uniform(20, 200) for _ in range(m)]
        terms = [[(j, r.uniform(0.5, 12)) for j in range(n) if r.random() < 0.35]
                 for _ in range(m)]
        for j in range(n):
            if not any(j == jj for ts in terms for jj, a in ts):
                terms[r.randrange(m)].append((j, r.uniform(1, 5)))
        text = w_model(n, m, c, lb, ub, ops, rhs, terms)
        rc, out, err = run_text(text)
        md = parse_model(text)
        errs = check_optimal(md, out or {}, True) if rc == 0 and out else ["no output"]
        if errs:
            print("SCALE FAIL resource", i, n, m, errs[:5], err[:200])
            return 1
        ncase += 1
    # Large degenerate zero-RHS box system.
    for i in range(4):
        n = r.randint(30, 60); m = r.randint(30, 60)
        c = [r.uniform(-5, 5) for _ in range(n)]
        lb = [0.0] * n; ub = [r.uniform(8, 30) for _ in range(n)]
        ops, rhs, terms = [], [], []
        for _ in range(m):
            op = "=" if r.random() < 0.6 else r.choice(["<=", ">="])
            ts = [(j, r.uniform(-3, 3)) for j in range(n) if r.random() < 0.7]
            if not ts:
                ts = [(0, 1.0)]
            ops.append(op); rhs.append(0.0); terms.append(ts)
        text = w_model(n, m, c, lb, ub, ops, rhs, terms)
        rc, out, err = run_text(text)
        md = parse_model(text)
        errs = check_optimal(md, out or {}, True) if rc == 0 and out else ["no output"]
        if errs:
            print("SCALE FAIL degen", i, n, m, errs[:5], err[:200])
            return 1
        ncase += 1
    print(f"SCALE OK cases={ncase} elapsed={time.time()-t0:.3f}s")

    # Klee-Minty style chain (min -x_n) with Bland anti-cycling.
    for n in (10, 14):
        mm = n
        c = [0.0] * n; c[n - 1] = -1.0
        lb = [0.0] * n; ub = [math.inf] * n
        ops = ["<="] * mm; rhs = [1.0] + [2.0] * (mm - 1)
        terms = [[(0, 1.0)]]
        for k in range(1, n):
            terms.append([(k - 1, 1.0), (k, 2.0)])
        text = w_model(n, mm, c, lb, ub, ops, rhs, terms)
        tA = time.time()
        rc, out, err = run_text(text)
        dt = time.time() - tA
        md = parse_model(text)
        errs = check_optimal(md, out or {}, True) if rc == 0 and out else ["no output"]
        if errs:
            print("SCALE FAIL KM", n, errs[:5], err[:200])
            return 1
        print(f"KM n={n} obj={out['objective']:.12g} elapsed={dt:.3f}s OK")
    return 0


def audit_bench():
    """Independently re-verify the exact 120 built-in bench instances exported
    by `lpdual bench-export`, using this script's own parser-independent
    checker (model arrives as structured JSON)."""
    exe = ROOT / "lpdual"
    p = subprocess.run([str(exe), "bench-export"], capture_output=True,
                       text=True, timeout=180)
    if p.returncode != 0:
        print("bench-export failed rc", p.returncode, p.stderr[:500])
        return 2
    recs = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
    if len(recs) != 120:
        print("expected 120 records, got", len(recs))
        return 1
    hard_fail = 0
    strict_lit = 0
    counts = {0: 0, 1: 0, 2: 0}
    for rec in recs:
        st = rec["status"]
        counts[st] += 1
        md = dict(n=rec["n"], m=rec["m"], c=rec["c"],
                  lb=[pb(s) for s in rec["lb"]], ub=[pb(s) for s in rec["ub"]],
                  op=rec["op"], rhs=rec["rhs"], A=rec["A"])
        out = rec["cert"]
        if st == 0:
            errs = check_optimal(md, out, True)
        elif st == 1:
            errs = check_infeasible(md, out, True)
        else:
            errs = check_unbounded(md, out, True)
        hard = [e for e in errs if "STRICT literal" not in e]
        lit = [e for e in errs if "STRICT literal" in e]
        if hard:
            hard_fail += 1
            print(f"AUDIT FAIL k={rec['k']} st={st}: {'; '.join(hard)[:500]}")
        if lit:
            strict_lit += 1
            if strict_lit <= 10:
                print(f"AUDIT LIT k={rec['k']}: {'; '.join(lit)[:300]}")
    print(f"AUDIT BENCH records={len(recs)} counts={counts} "
          f"hard_fail={hard_fail} strict_literal_warnings={strict_lit}")
    return 1 if hard_fail else 0


def main():
    global passed
    if "--audit-bench" in sys.argv:
        return audit_bench()
    if "--scale" in sys.argv:
        return run_scale()
    if not BIN.exists():
        print(f"binary not found: {BIN}", file=sys.stderr)
        return 2
    check_case("basic1", BASIC_1, "OPTIMAL")
    check_case("basic2", BASIC_2, "INFEASIBLE")
    check_case("basic3", BASIC_3, "UNBOUNDED")
    check_case("beale", BEALE, "OPTIMAL")
    # Beale exact known optimum
    rc, out, err = run_text(BEALE)
    if rc == 0 and out and abs(out["objective"] + 1.25) < 1e-9:
        passed += 1
    else:
        failures.append(f"[beale-value] obj={out} err={err[:200]}")

    for i in range(25):
        check_case(f"boxopt-{i}", gen_box_opt(1000 + i), "OPTIMAL")
    for i in range(8):
        check_case(f"freeopt-{i}", gen_box_opt(2000 + i, free=True), "OPTIMAL")
    for i in range(12):
        check_case(f"resource-{i}", gen_resource(3000 + i), "OPTIMAL")
    for i in range(10):
        check_case(f"degen-{i}", gen_degenerate(4000 + i), "OPTIMAL")
    for i in range(15):
        check_case(f"infeas-{i}", gen_infeasible(5000 + i), "INFEASIBLE")
    for i in range(15):
        check_case(f"unbounded-{i}", gen_unbounded(6000 + i), "UNBOUNDED")
    for name, text, exp in EDGE_CASES:
        check_case(name, text, exp)
    for name, text in INVALID_TEXTS:
        check_case(name, text, "INVALID")

    print(f"passed checks: {passed}")
    print(f"strict-literal edge warnings: {len(strict_lit_fail)}")
    for s in strict_lit_fail[:20]:
        print("  LIT", s)
    if failures:
        print(f"FAILURES: {len(failures)}")
        for f in failures:
            print("  FAIL", f)
        return 1
    print("CERT BATTERY OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

