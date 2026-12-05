#!/usr/bin/env python3
"""CLI entrypoint for minhashlsh."""

import json
import math
import sys
from pathlib import Path

from minhashlsh import run_scenario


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
    docs = payload.get("documents")
    if not isinstance(docs, list):
        return "documents must be list"
    seen = set()
    for di, d in enumerate(docs):
        if not isinstance(d, dict) or not isinstance(d.get("doc_id"), str) or not d["doc_id"].strip() or not isinstance(d.get("text"), str):
            return f"documents[{di}] invalid"
        if d["doc_id"] in seen:
            return f"duplicate doc_id {d['doc_id']}"
        seen.add(d["doc_id"])
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op not in ("deduplicate", "pair_similarity"):
            return f"operations[{i}].op unknown"
        if item.get("shingle_mode") not in ("word", "char"):
            return f"operations[{i}].shingle_mode invalid"
        for k in ("shingle_k", "num_perm"):
            if not _is_strict_int(item.get(k)) or item[k] <= 0:
                return f"operations[{i}].{k} must be positive int"
        if not _is_strict_int(item.get("seed")):
            return f"operations[{i}].seed must be int"
        if op == "pair_similarity":
            if not isinstance(item.get("doc_a"), str) or not isinstance(item.get("doc_b"), str):
                return f"operations[{i}] doc_a/doc_b invalid"
        else:
            for k in ("bands", "rows"):
                if not _is_strict_int(item.get(k)) or item[k] <= 0:
                    return f"operations[{i}].{k} must be positive int"
            th = item.get("threshold")
            if not _is_finite_num(th) or not (0.0 <= th <= 1.0):
                return f"operations[{i}].threshold invalid"
            if item.get("verify_mode") not in ("exact", "minhash", "none"):
                return f"operations[{i}].verify_mode invalid"
            if item.get("keep_policy", "first_id") not in ("first_id", "longest"):
                return f"operations[{i}].keep_policy invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: minhashlsh_check.py <input1.json> [input2.json ...]\n")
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
            results = run_scenario(payload["documents"], payload["operations"])
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
