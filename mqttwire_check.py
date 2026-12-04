#!/usr/bin/env python3
"""CLI entrypoint for mqttwire."""
import json
import sys
from pathlib import Path

from mqttwire import run_scenario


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
        if op == "decode_packet":
            if not isinstance(item.get("hex"), str):
                return f"operations[{i}].hex must be str"
            pv = item.get("protocol_version", 4)
            if isinstance(pv, bool) or pv not in (4, 5):
                return f"operations[{i}].protocol_version must be 4 or 5"
        elif op == "validate_filter":
            if not isinstance(item.get("filter"), str):
                return f"operations[{i}].filter must be str"
        elif op == "match_topic":
            if not isinstance(item.get("topic"), str):
                return f"operations[{i}].topic must be str"
            flts = item.get("filters")
            if not isinstance(flts, list) or not all(isinstance(x, str) for x in flts):
                return f"operations[{i}].filters must be list[str]"
        else:
            return f"operations[{i}].op unsupported"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: mqttwire_check.py <input1.json> [input2.json ...]\n")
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
