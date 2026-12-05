#!/usr/bin/env python3
"""CLI entrypoint for zonecheck."""

import json
import sys
from pathlib import Path

from zonecheck import run_operations, normalize_origin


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
        op = item.get("op")
        if op not in ("parse", "audit"):
            return f"operations[{i}].op must be 'parse' or 'audit'"
        origin = item.get("origin")
        if not isinstance(origin, str) or not origin.strip():
            return f"operations[{i}].origin must be a non-empty string"
        try:
            normalize_origin(origin)
        except Exception:
            return f"operations[{i}].origin must be a legal absolute domain name: {origin!r}"
        if "default_ttl" in item and item["default_ttl"] is not None:
            dt = item["default_ttl"]
            if not _is_strict_int(dt) or dt < 0 or dt > 2147483647:
                return f"operations[{i}].default_ttl must be an integer in [0, 2147483647] or null"
        zt = item.get("zone_text")
        if not isinstance(zt, str):
            return f"operations[{i}].zone_text must be a string"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: zonecheck_check.py <input1.json> [input2.json ...]\n")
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
