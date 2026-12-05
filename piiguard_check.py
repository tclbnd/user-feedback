#!/usr/bin/env python3
"""CLI entrypoint for piiguard."""

import json
import sys
from pathlib import Path

from piiguard import run_operations

VALID_TYPES = {"CN_ID", "BANK_CARD", "EMAIL", "CN_PHONE", "IPV4"}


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
        if op not in ("detect", "redact", "restore"):
            return f"operations[{i}].op must be detect, redact, or restore"
        if not isinstance(item.get("text"), str):
            return f"operations[{i}].text must be a string"
        if op in ("detect", "redact"):
            types = item.get("types")
            if types is not None:
                if not isinstance(types, list) or not types or not all(isinstance(t, str) and t in VALID_TYPES for t in types):
                    return f"operations[{i}].types must be null or non-empty list of valid PII types"
        if op == "redact":
            mode = item.get("mode", "token")
            if mode not in ("token", "mask"):
                return f"operations[{i}].mode must be 'token' or 'mask'"
        if op == "restore":
            vault = item.get("vault")
            if not isinstance(vault, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in vault.items()):
                return f"operations[{i}].vault must be an object mapping strings to strings"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: piiguard_check.py <input1.json> [input2.json ...]\n")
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
