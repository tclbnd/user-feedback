#!/usr/bin/env python3
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = os.environ.get("EUFSM_BINARY", str(ROOT / "eufsmt"))


def run_lines(lines):
    fd, path = tempfile.mkstemp(suffix=".txt", dir=os.environ.get("TMPDIR"))
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write("\n".join(lines) + "\n")
        r = subprocess.run([BINARY, "run", path], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
    finally:
        Path(path).unlink(missing_ok=True)


def check_model(lines, out):
    assert out["status"] == "SAT" and out["verified"] is True
    text = "\n".join(lines)
    # Very small independent checker for the grammar used by these cases.
    model = {k: int(v) for k, v in out["model"].items()}
    funcs = out["functions"]

    def eval_term(t):
        t = t.strip()
        if "(" in t:
            name, args = t[:-1].split("(", 1)
            vals = [eval_term(a) for a in args.split(",")]
            key = ",".join(str(v) for v in vals)
            assert name in funcs and key in funcs[name], (name, key, funcs)
            return int(funcs[name][key])
        return model[t]

    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#") or s.startswith("CASE ") or s == "SOLVE":
            continue
        clause_ok = False
        for atom in s.split("|"):
            a = atom.strip()
            if "<=" in a:
                left, c = a.split("<=")
                x, y = left.split("-", 1)
                clause_ok |= eval_term(x) - eval_term(y) <= int(c)
            elif "!=" in a:
                x, y = a.split("!=", 1)
                clause_ok |= eval_term(x) != eval_term(y)
            elif "=" in a:
                x, y = a.split("=", 1)
                clause_ok |= eval_term(x) == eval_term(y)
        assert clause_ok, (raw, out)

    # Congruence: equal integer argument tuples must use one function value.
    for name, mapping in funcs.items():
        seen = {}
        for key, value in mapping.items():
            assert key not in seen or seen[key] == value
            seen[key] = value


def check_core(lines, out):
    assert out["status"] == "UNSAT"
    core = out["core"]
    assert core == sorted(set(core)) and core
    clause_lines = [x for x in lines if x.strip() and not x.strip().startswith(("CASE ", "#")) and x.strip() != "SOLVE"]
    reduced = ["CASE core"] + [clause_lines[i] for i in core] + ["SOLVE"]
    reduced_out = run_lines(reduced)[0]
    assert reduced_out["status"] == "UNSAT", (core, reduced_out)
    for i in core:
        trial = ["CASE minimal"] + [clause_lines[j] for j in core if j != i] + ["SOLVE"]
        trial_out = run_lines(trial)[0]
        assert trial_out["status"] == "SAT", (i, core, trial_out)


def main():
    outs = run_lines([
        "CASE clamp_map_conflict",
        "a - b <= 0",
        "b - a <= 0",
        "f(a) != f(b)",
        "SOLVE",
    ])
    assert outs[0]["status"] == "UNSAT", outs[0]
    check_core([
        "CASE clamp_map_conflict",
        "a - b <= 0",
        "b - a <= 0",
        "f(a) != f(b)",
        "SOLVE",
    ], outs[0])
    assert outs[0]["core"] == [0, 1, 2], outs[0]

    lines = [
        "CASE deep_nested_equivalence",
        "x0 = x1", "x1 = x2", "x2 = x3", "x3 = x4",
        "f(f(f(f(x0)))) != f(f(f(f(x4))))",
        "SOLVE",
    ]
    out = run_lines(lines)[0]
    assert out["status"] == "UNSAT" and out["core"] == [0, 1, 2, 3, 4], out
    check_core(lines, out)

    lines = [
        "CASE branch_rollback",
        "a - b <= 0",
        "b - a <= 0",
        "f(a) != f(b) | safe0 = safe0",
        "f(a) != f(b) | safe1 = safe1",
        "g(a) != g(b) | safe2 = safe2",
        "SOLVE",
    ]
    out = run_lines(lines)[0]
    assert out["status"] == "SAT" and out["verified"] is True, out
    check_model(lines, out)

    lines = [
        "CASE branch_all_traps",
        "a = b", "b = c",
        "f(a) != f(c) | x = y",
        "g(a) != g(c) | x = y",
        "SOLVE",
    ]
    out = run_lines(lines)[0]
    # Each disjunction has one false trap and one satisfiable equality, so SAT.
    assert out["status"] == "SAT", out
    check_model(lines, out)

    lines = [
        "CASE hidden_cycle",
        "p - q <= 499999999999",
        "q - r <= 499999999999",
        "r - p <= -999999999999",
        "SOLVE",
    ]
    out = run_lines(lines)[0]
    assert out["status"] == "UNSAT" and out["core"] == [0, 1, 2], out
    check_core(lines, out)

    lines = [
        "CASE offset_nonzero_is_sat",
        "x - y <= -2",
        "y - x <= 2",
        "f(x) != f(y)",
        "SOLVE",
    ]
    out = run_lines(lines)[0]
    assert out["status"] == "SAT", out
    check_model(lines, out)
    assert out["model"]["x"] - out["model"]["y"] == -2

    print("test_narrative: OK")


if __name__ == "__main__":
    main()
