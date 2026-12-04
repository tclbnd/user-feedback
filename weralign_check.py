#!/usr/bin/env python3
"""CLI entrypoint for weralign."""

import json
import sys
from pathlib import Path

from weralign import run_scenario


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
        if not isinstance(item, dict) or item.get("op") != "evaluate":
            return f"operations[{i}] invalid op"
        if item.get("unit") not in ("word", "char"):
            return f"operations[{i}].unit invalid"
        for bk in ("normalize", "strip_diacritics"):
            if bk in item and not isinstance(item[bk], bool):
                return f"operations[{i}].{bk} must be bool"
        if "remove_fillers" in item and item["remove_fillers"] is not None:
            rf = item["remove_fillers"]
            if not isinstance(rf, list) or not all(isinstance(x, str) for x in rf):
                return f"operations[{i}].remove_fillers invalid"
        pairs = item.get("pairs")
        if not isinstance(pairs, list) or not pairs:
            return f"operations[{i}].pairs must be non-empty list"
        for j, pr in enumerate(pairs):
            if not isinstance(pr, dict) or not isinstance(pr.get("utt_id"), str) or not pr["utt_id"].strip():
                return f"operations[{i}].pairs[{j}].utt_id invalid"
            if not isinstance(pr.get("reference"), str) or not isinstance(pr.get("hypothesis"), str):
                return f"operations[{i}].pairs[{j}] ref/hyp must be str"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: weralign_check.py <input1.json> [input2.json ...]\n")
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
