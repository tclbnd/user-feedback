"""Minimal baseline Makefile planner."""

import re


def plan_build(makefile, targets=None, fs_mtimes=None, overrides=None):
    mtimes = dict(fs_mtimes or {})
    vars_map = dict(overrides or {})
    rules = {}
    first_target = None
    cur_targets = []

    for raw in makefile.splitlines():
        if raw.startswith("\t"):
            for t in cur_targets:
                rules[t]["cmds"].append(raw[1:])
            continue
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" in line and ":" not in line.split("=", 1)[0]:
            k, v = line.split("=", 1)
            k = k.rstrip(":?+ ").strip()
            vars_map[k] = v.strip()
            cur_targets = []
            continue
        if ":" in line:
            lhs, rhs = line.split(":", 1)
            tlist = lhs.split()
            deps = rhs.split()
            cur_targets = tlist
            for t in tlist:
                if first_target is None and t != ".PHONY":
                    first_target = t
                rules[t] = {"deps": deps, "cmds": []}

    req_targets = targets or ([first_target] if first_target else [])
    steps = []
    built = set()

    def expand(s, target, deps):
        def repl(m):
            return vars_map.get(m.group(1), "")
        s = re.sub(r"\$\(([^)]+)\)", repl, s)
        s = s.replace("$@", target)
        if deps:
            s = s.replace("$<", deps[0]).replace("$^", " ".join(deps))
        return s

    def visit(t):
        if t in built:
            return
        if t not in rules:
            return
        r = rules[t]
        for d in r["deps"]:
            visit(d)
        need = (t not in mtimes) or any((d in built) or mtimes.get(d, 0) > mtimes.get(t, -1) for d in r["deps"])
        if need:
            built.add(t)
            steps.append({
                "target": t,
                "reason": "MISSING" if t not in mtimes else "OUTDATED",
                "commands": [expand(c, t, r["deps"]) for c in r["cmds"]],
            })

    for t in req_targets:
        visit(t)

    return {
        "op": "plan",
        "ok": True,
        "error_code": None,
        "variables": vars_map,
        "up_to_date": len(steps) == 0,
        "steps": steps,
    }


def run_operations(operations):
    return [
        plan_build(
            item["makefile"],
            item.get("targets"),
            item.get("fs_mtimes"),
            item.get("overrides"),
        )
        for item in operations
    ]
