#!/usr/bin/env python3
"""CLI entrypoint for rougebleu."""

import json
import math
import sys
from pathlib import Path

from rougebleu import run_operations

VALID_SMOOTH = {"none", "floor", "add1", "exp"}
VALID_ROUGE = {"rouge1", "rouge2", "rougeL", "rougeLsum"}


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be a non-empty string"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be a non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be an object"
        op = item.get("op")
        if op not in ("bleu", "rouge"):
            return f"operations[{i}].op must be 'bleu' or 'rouge'"
        lc = item.get("lowercase", False)
        if not isinstance(lc, bool):
            return f"operations[{i}].lowercase must be a boolean"
        samples = item.get("samples")
        if not isinstance(samples, list) or not samples:
            return f"operations[{i}].samples must be a non-empty list"
        for j, s in enumerate(samples):
            if not isinstance(s, dict):
                return f"operations[{i}].samples[{j}] must be an object"
            if not isinstance(s.get("candidate"), str):
                return f"operations[{i}].samples[{j}].candidate must be a string"
            refs = s.get("references")
            if not isinstance(refs, list) or not refs or not all(isinstance(r, str) for r in refs):
                return f"operations[{i}].samples[{j}].references must be a non-empty list of strings"
        if op == "bleu":
            mn = item.get("max_n", 4)
            if not _is_strict_int(mn) or not (1 <= mn <= 4):
                return f"operations[{i}].max_n must be integer in [1, 4]"
            sm = item.get("smoothing", "none")
            if sm not in VALID_SMOOTH:
                return f"operations[{i}].smoothing invalid"
            eps = item.get("epsilon", 0.1)
            if not _is_finite_num(eps) or eps <= 0:
                return f"operations[{i}].epsilon must be positive number"
        else:
            ms = item.get("metrics")
            if not isinstance(ms, list) or not ms or not all(isinstance(m, str) and m in VALID_ROUGE for m in ms):
                return f"operations[{i}].metrics invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: rougebleu_check.py <input1.json> [input2.json ...]\n")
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
            results = run_operations(payload["operations"])
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
