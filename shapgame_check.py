#!/usr/bin/env python3
"""CLI entrypoint for shapgame."""
import json
import math
import sys
from pathlib import Path

from shapgame import run_scenario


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
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        feats = item.get("features")
        if (
            not isinstance(feats, list) or not (1 <= len(feats) <= 8)
            or not all(isinstance(f, str) and f.strip() and "," not in f for f in feats)
            or len(set(feats)) != len(feats)
        ):
            return f"operations[{i}].features invalid"
        if op == "exact_shapley":
            coal = item.get("coalitions")
            if not isinstance(coal, dict) or not all(isinstance(k, str) and _is_num(v) for k, v in coal.items()):
                return f"operations[{i}].coalitions invalid"
        elif op == "kernel_shap":
            if not _is_num(item.get("base_value")) or not _is_num(item.get("full_value")):
                return f"operations[{i}].base/full_value invalid"
            sps = item.get("samples")
            if not isinstance(sps, list):
                return f"operations[{i}].samples must be list"
            for j, sp in enumerate(sps):
                if not isinstance(sp, dict) or not isinstance(sp.get("mask"), list) or not _is_num(sp.get("value")):
                    return f"operations[{i}].samples[{j}] invalid"
        else:
            return f"operations[{i}].op unsupported"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: shapgame_check.py <input1.json> [input2.json ...]\n")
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
