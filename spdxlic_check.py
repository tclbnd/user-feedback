#!/usr/bin/env python3
"""CLI entrypoint for spdxlic."""

import json
import sys
from pathlib import Path

from spdxlic import run_scenario


def _check_str_list(v, label, allow_empty=False):
    if not isinstance(v, list):
        return f"{label} must be a list"
    if not allow_empty and not v:
        return f"{label} must be non-empty"
    if not all(isinstance(x, str) and x.strip() for x in v):
        return f"{label} elements must be non-empty strings"
    return None


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be a non-empty string"
    for field in ("known_licenses", "known_exceptions"):
        if field in payload and payload[field] is not None:
            err = _check_str_list(payload[field], field, allow_empty=False)
            if err:
                return err
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be a non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be an object"
        op = item.get("op")
        if not isinstance(item.get("expr"), str):
            return f"operations[{i}].expr must be a string"
        if op == "normalize":
            pass
        elif op == "evaluate":
            for pf in ("allowed", "denied"):
                if pf in item and item[pf] is not None:
                    err = _check_str_list(item[pf], f"operations[{i}].{pf}", allow_empty=True)
                    if err:
                        return err
        else:
            return f"operations[{i}].op must be 'normalize' or 'evaluate'"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: spdxlic_check.py <input1.json> [input2.json ...]\n")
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
            results = run_scenario(
                payload["operations"],
                payload.get("known_licenses"),
                payload.get("known_exceptions"),
            )
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
