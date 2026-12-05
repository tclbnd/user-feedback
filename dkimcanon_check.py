#!/usr/bin/env python3
"""CLI entrypoint for dkimcanon."""

import json
import sys
from pathlib import Path

from dkimcanon import run_scenario


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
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
        if op == "parse_tag_list":
            if not isinstance(item.get("value"), str):
                return f"operations[{i}].value must be string"
        elif op == "canon_body":
            if not isinstance(item.get("body"), str) or item.get("algo") not in ("simple", "relaxed"):
                return f"operations[{i}] invalid canon_body"
            if "body_len" in item and item["body_len"] is not None:
                if not _is_strict_int(item["body_len"]) or item["body_len"] < 0:
                    return f"operations[{i}].body_len invalid"
        elif op == "build_signing_input":
            hdrs = item.get("headers")
            if not isinstance(hdrs, list) or not all(isinstance(h, dict) and isinstance(h.get("name"), str) and h["name"] and isinstance(h.get("value"), str) for h in hdrs):
                return f"operations[{i}].headers invalid"
            if not isinstance(item.get("dkim_header_value"), str) or not isinstance(item.get("body"), str):
                return f"operations[{i}] dkim_header_value/body invalid"
            if "dkim_header_name" in item and (not isinstance(item["dkim_header_name"], str) or not item["dkim_header_name"]):
                return f"operations[{i}].dkim_header_name invalid"
        else:
            return f"operations[{i}].op unknown"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: dkimcanon_check.py <input1.json> [input2.json ...]\n")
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
            results = run_scenario(payload["operations"])
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
