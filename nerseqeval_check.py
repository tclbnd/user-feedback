#!/usr/bin/env python3
"""CLI entrypoint for nerseqeval."""
import json
import sys
from pathlib import Path

from nerseqeval import run_scenario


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
        if not isinstance(item, dict) or item.get("op") != "evaluate":
            return f"operations[{i}] invalid op"
        if item.get("scheme") not in ("IOB1", "IOB2", "IOBES"):
            return f"operations[{i}].scheme invalid"
        if "strict" in item and not isinstance(item["strict"], bool):
            return f"operations[{i}].strict must be bool"
        seqs = item.get("sequences")
        if not isinstance(seqs, list) or not seqs:
            return f"operations[{i}].sequences must be non-empty list"
        for j, s in enumerate(seqs):
            if not isinstance(s, dict) or not isinstance(s.get("seq_id"), str) or not s["seq_id"].strip():
                return f"operations[{i}].sequences[{j}].seq_id invalid"
            for fk in ("gold", "pred"):
                v = s.get(fk)
                if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                    return f"operations[{i}].sequences[{j}].{fk} invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: nerseqeval_check.py <input1.json> [input2.json ...]\n")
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
