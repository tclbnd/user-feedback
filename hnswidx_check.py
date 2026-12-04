#!/usr/bin/env python3
"""CLI entrypoint for hnswidx."""

import json
import math
import sys
from pathlib import Path

from hnswidx import run_scenario


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be non-empty string"
    for k in ("dim", "m", "ef_construction"):
        if not _is_strict_int(payload.get(k)) or payload[k] <= 0:
            return f"{k} must be positive int"
    if payload.get("metric") not in ("l2", "cosine"):
        return "metric invalid"
    if payload.get("select_mode", "heuristic") not in ("simple", "heuristic"):
        return "select_mode invalid"
    if "keep_pruned" in payload and not isinstance(payload["keep_pruned"], bool):
        return "keep_pruned must be bool"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op == "insert":
            if not isinstance(item.get("node_id"), str) or not item["node_id"].strip():
                return f"operations[{i}].node_id invalid"
            vec = item.get("vector")
            if not isinstance(vec, list) or not vec or not all(_is_finite_num(x) for x in vec):
                return f"operations[{i}].vector invalid"
            lvl = item.get("level")
            if not _is_strict_int(lvl) or lvl < 0:
                return f"operations[{i}].level invalid"
        elif op == "delete":
            if not isinstance(item.get("node_id"), str) or not item["node_id"].strip():
                return f"operations[{i}].node_id invalid"
        elif op == "search":
            q = item.get("query")
            if not isinstance(q, list) or not q or not all(_is_finite_num(x) for x in q):
                return f"operations[{i}].query invalid"
            if not _is_strict_int(item.get("k")) or item["k"] <= 0 or not _is_strict_int(item.get("ef_search")) or item["ef_search"] <= 0:
                return f"operations[{i}] k/ef_search invalid"
        elif op == "inspect":
            pass
        else:
            return f"operations[{i}].op unknown"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: hnswidx_check.py <input1.json> [input2.json ...]\n")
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
                payload["dim"],
                payload["metric"],
                payload["m"],
                payload["ef_construction"],
                payload.get("select_mode", "heuristic"),
                payload.get("keep_pruned", True),
                payload["operations"],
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
