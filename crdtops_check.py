#!/usr/bin/env python3
"""CLI entrypoint for crdtops."""

import json
import sys
from pathlib import Path

from crdtops import run_scenario

VALID_TYPES = {"pn_counter", "lww_set", "or_set"}


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be non-empty string"
    ctype = payload.get("crdt_type")
    if ctype not in VALID_TYPES:
        return "crdt_type invalid"
    reps = payload.get("replicas")
    if not isinstance(reps, list) or not reps or not all(isinstance(r, str) and r.strip() for r in reps) or len(set(reps)) != len(reps):
        return "replicas invalid"
    bias = payload.get("lww_bias", "add")
    if bias not in ("add", "remove"):
        return "lww_bias invalid"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op in ("inc", "dec"):
            if not isinstance(item.get("replica"), str) or not _is_strict_int(item.get("delta")) or item["delta"] <= 0:
                return f"operations[{i}] invalid inc/dec"
        elif op in ("add", "remove"):
            if not isinstance(item.get("replica"), str) or not isinstance(item.get("element"), str):
                return f"operations[{i}] invalid add/remove"
            if "ts" in item and (not _is_strict_int(item["ts"]) or item["ts"] < 0):
                return f"operations[{i}].ts invalid"
        elif op == "merge":
            if not isinstance(item.get("src"), str) or not isinstance(item.get("dst"), str):
                return f"operations[{i}] invalid merge"
        elif op == "query":
            if not isinstance(item.get("replica"), str):
                return f"operations[{i}] invalid query"
        elif op == "verify_laws":
            rs = item.get("replicas")
            if not isinstance(rs, list) or len(rs) not in (2, 3) or not all(isinstance(r, str) for r in rs):
                return f"operations[{i}].replicas invalid"
        else:
            return f"operations[{i}].op unknown"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: crdtops_check.py <input1.json> [input2.json ...]\n")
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
            results = run_scenario(payload["crdt_type"], payload["replicas"], payload.get("lww_bias", "add"), payload["operations"])
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
