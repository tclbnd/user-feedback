#!/usr/bin/env python3
"""CLI entrypoint for promqlx."""

import json
import math
import sys
from pathlib import Path

from promqlx import run_scenario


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
    series = payload.get("series")
    if not isinstance(series, list):
        return "series must be a list"
    for i, s in enumerate(series):
        if not isinstance(s, dict):
            return f"series[{i}] must be an object"
        met = s.get("metric")
        if not isinstance(met, dict) or not isinstance(met.get("__name__"), str) or not met["__name__"]:
            return f"series[{i}].metric must be object with non-empty __name__"
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in met.items()):
            return f"series[{i}].metric labels must be string->string"
        pts = s.get("samples")
        if not isinstance(pts, list):
            return f"series[{i}].samples must be a list"
        prev_ts = None
        for j, pt in enumerate(pts):
            if not isinstance(pt, list) or len(pt) != 2 or not _is_strict_int(pt[0]) or pt[0] < 0 or not _is_finite_num(pt[1]):
                return f"series[{i}].samples[{j}] invalid"
            if prev_ts is not None and pt[0] <= prev_ts:
                return f"series[{i}].samples must be strictly increasing in timestamp"
            prev_ts = pt[0]
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be a non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be an object"
        if item.get("op") != "eval":
            return f"operations[{i}].op must be 'eval'"
        if not isinstance(item.get("query"), str):
            return f"operations[{i}].query must be a string"
        et = item.get("eval_time")
        if not _is_strict_int(et) or et < 0:
            return f"operations[{i}].eval_time must be non-negative integer"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: promqlx_check.py <input1.json> [input2.json ...]\n")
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
            results = run_scenario(payload["series"], payload["operations"])
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
