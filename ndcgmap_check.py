#!/usr/bin/env python3
"""CLI entrypoint for ndcgmap."""
import json
import math
import sys
from pathlib import Path

from ndcgmap import run_scenario


def _is_num(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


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
        k = item.get("k")
        if isinstance(k, bool) or not isinstance(k, int) or k < 1:
            return f"operations[{i}].k must be positive int"
        gm = item.get("gain_mode", "exp")
        if gm not in ("exp", "linear"):
            return f"operations[{i}].gain_mode invalid"
        rt = item.get("rel_threshold", 1)
        if not _is_num(rt) or rt <= 0:
            return f"operations[{i}].rel_threshold must be > 0"
        qs = item.get("queries")
        if not isinstance(qs, list) or not qs:
            return f"operations[{i}].queries must be non-empty list"
        for j, q in enumerate(qs):
            if not isinstance(q, dict) or not isinstance(q.get("query_id"), str) or not q["query_id"].strip():
                return f"operations[{i}].queries[{j}].query_id invalid"
            qr = q.get("qrels")
            if not isinstance(qr, dict) or not all(isinstance(dk, str) and _is_num(dv) for dk, dv in qr.items()):
                return f"operations[{i}].queries[{j}].qrels invalid"
            rk = q.get("ranking")
            if not isinstance(rk, list) or not all(isinstance(d, str) for d in rk):
                return f"operations[{i}].queries[{j}].ranking invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: ndcgmap_check.py <input1.json> [input2.json ...]\n")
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
