#!/usr/bin/env python3
"""CLI entrypoint for makefilex."""

import json
import sys
from pathlib import Path

from makefilex import run_operations


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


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
        if item.get("op") != "plan":
            return f"operations[{i}].op must be 'plan'"
        if not isinstance(item.get("makefile"), str):
            return f"operations[{i}].makefile must be a string"
        tgts = item.get("targets")
        if tgts is not None:
            if not isinstance(tgts, list) or not tgts or not all(isinstance(t, str) and t.strip() for t in tgts):
                return f"operations[{i}].targets must be null or non-empty list of strings"
        fs = item.get("fs_mtimes")
        if fs is not None:
            if not isinstance(fs, dict) or not all(isinstance(k, str) and _is_strict_int(v) and v >= 0 for k, v in fs.items()):
                return f"operations[{i}].fs_mtimes must map strings to non-negative integers"
        ov = item.get("overrides")
        if ov is not None:
            if not isinstance(ov, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in ov.items()):
                return f"operations[{i}].overrides must map strings to strings"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: makefilex_check.py <input1.json> [input2.json ...]\n")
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
