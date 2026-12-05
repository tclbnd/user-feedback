#!/usr/bin/env python3
"""CLI entrypoint for sinkhornot."""
import json
import math
import sys
from pathlib import Path

from sinkhornot import run_scenario


def _is_num(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _is_int(v):
    return not isinstance(v, bool) and isinstance(v, int)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be non-empty string"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op not in ("balanced_ot", "unbalanced_ot"):
            return f"operations[{i}].op unsupported"
        for vec in ("a", "b"):
            v = item.get(vec)
            if not isinstance(v, list) or not all(_is_num(x) for x in v):
                return f"operations[{i}].{vec} invalid"
        cost = item.get("cost")
        if not isinstance(cost, list) or not all(isinstance(r, list) and all(_is_num(x) for x in r) for r in cost):
            return f"operations[{i}].cost invalid"
        eps = item.get("eps")
        if not _is_num(eps) or eps <= 0:
            return f"operations[{i}].eps must be > 0"
        if op == "unbalanced_ot":
            rm = item.get("reg_m")
            if not _is_num(rm) or rm <= 0:
                return f"operations[{i}].reg_m must be > 0"
        else:
            if "normalize_marginals" in item and not isinstance(item["normalize_marginals"], bool):
                return f"operations[{i}].normalize_marginals must be bool"
        mi = item.get("max_iter", 500)
        if not _is_int(mi) or mi < 1:
            return f"operations[{i}].max_iter invalid"
        tol = item.get("tol", 1e-9)
        if not _is_num(tol) or tol <= 0:
            return f"operations[{i}].tol invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: sinkhornot_check.py <input1.json> [input2.json ...]\n")
        return 2
    reports = []
    any_invalid = False
    for raw_path in args:
        p = Path(raw_path)
        payload = None
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            err = validate_payload(payload)
            if err is not None:
                any_invalid = True
                name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
                reports.append({"name": name, "valid": False, "error": err, "results": []})
                continue
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": run_scenario(payload["operations"])})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})
    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
