#!/usr/bin/env python3
import json
import os
import random
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = os.environ.get("EUFSM_BINARY", str(ROOT / "eufsmt"))
TMP = os.environ.get("TMPDIR")


def run_lines(lines):
    fd, path = tempfile.mkstemp(suffix=".txt", dir=TMP)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write("\n".join(lines) + "\n")
        r = subprocess.run([BINARY, "run", path], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        return [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
    finally:
        Path(path).unlink(missing_ok=True)


def make_term(rng, depth=0):
    if depth >= 2 or rng.random() < 0.45:
        return rng.choice(["a", "b", "c", "x", "y"])
    return rng.choice(["f", "g"]) + "(" + make_term(rng, depth + 1) + ")"


def make_atom(rng):
    kind = rng.randrange(4)
    t1 = make_term(rng)
    t2 = make_term(rng)
    if kind == 0:
        return f"{t1} = {t2}"
    if kind == 1:
        return f"{t1} != {t2}"
    if kind == 2:
        return f"{t1} - {t2} <= {rng.randint(-5, 5)}"
    # Sometimes put a constant bound at the parser's allowed boundary.
    return f"{t1} - {t2} <= {rng.choice([-10**12, -3, -1, 0, 1, 3, 10**12])}"


def evaluate_case(clause_lines, out):
    model = {k: int(v) for k, v in out["model"].items()}
    funcs = out["functions"]

    def ev(term):
        term = term.strip()
        if "(" not in term:
            return model[term]
        name, arg = term[:-1].split("(", 1)
        arg_value = ev(arg)
        key = str(arg_value)
        assert name in funcs and key in funcs[name], (term, key, funcs)
        return int(funcs[name][key])

    for line in clause_lines:
        clause_ok = False
        for atom in line.split("|"):
            atom = atom.strip()
            if "<=" in atom:
                left, bound = atom.split("<=", 1)
                left = left.strip()
                t1, t2 = left.split("-", 1)
                clause_ok |= ev(t1) - ev(t2) <= int(bound)
            elif "!=" in atom:
                t1, t2 = atom.split("!=", 1)
                clause_ok |= ev(t1) != ev(t2)
            else:
                t1, t2 = atom.split("=", 1)
                clause_ok |= ev(t1) == ev(t2)
        assert clause_ok, (line, out)


def validate_core(clause_lines, core):
    assert core and core == sorted(set(core))
    core_lines = ["CASE fuzz_core"] + [clause_lines[i] for i in core] + ["SOLVE"]
    assert run_lines(core_lines)[0]["status"] == "UNSAT"
    for removed in core:
        trial = ["CASE fuzz_min"] + [clause_lines[i] for i in core if i != removed] + ["SOLVE"]
        status = run_lines(trial)[0]["status"]
        assert status == "SAT", (removed, core, status)


def main():
    rng = random.Random(0xE5F517)
    stats = {"SAT": 0, "UNSAT": 0}
    for case_id in range(120):
        clause_count = rng.randint(2, 8)
        clause_lines = []
        for _ in range(clause_count):
            literals = [make_atom(rng) for _ in range(rng.randint(1, 3))]
            clause_lines.append(" | ".join(literals))
        lines = ["CASE fuzz_" + str(case_id)] + clause_lines + ["SOLVE"]
        out = run_lines(lines)[0]
        assert out["case"] == "fuzz_" + str(case_id), out
        if out["status"] == "SAT":
            stats["SAT"] += 1
            assert out["verified"] is True
            evaluate_case(clause_lines, out)
        else:
            stats["UNSAT"] += 1
            validate_core(clause_lines, out["core"])
    print("test_fuzz: OK", stats)


if __name__ == "__main__":
    main()
