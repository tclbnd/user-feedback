#!/usr/bin/env python3
"""CLI entrypoint for stunmsg."""
import json
import sys
from pathlib import Path

from stunmsg import run_scenario

VALID_CLASSES = {"request", "indication", "success_response", "error_response"}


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
        if op == "decode":
            if not isinstance(item.get("hex"), str):
                return f"operations[{i}].hex must be str"
            if "key" in item and item["key"] is not None and not isinstance(item["key"], str):
                return f"operations[{i}].key must be str|None"
        elif op == "encode":
            m = item.get("method")
            if isinstance(m, bool) or not isinstance(m, int) or not (0 <= m <= 0x0FFF):
                return f"operations[{i}].method invalid"
            if item.get("msg_class") not in VALID_CLASSES:
                return f"operations[{i}].msg_class invalid"
            if not isinstance(item.get("transaction_id"), str):
                return f"operations[{i}].transaction_id must be str"
            attrs = item.get("attributes")
            if not isinstance(attrs, list) or not all(isinstance(a, dict) for a in attrs):
                return f"operations[{i}].attributes must be list[dict]"
            if "key" in item and item["key"] is not None and not isinstance(item["key"], str):
                return f"operations[{i}].key must be str|None"
            if "add_fingerprint" in item and not isinstance(item["add_fingerprint"], bool):
                return f"operations[{i}].add_fingerprint must be bool"
        else:
            return f"operations[{i}].op unsupported"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: stunmsg_check.py <input1.json> [input2.json ...]\n")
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
