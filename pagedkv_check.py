#!/usr/bin/env python3
"""CLI entrypoint for pagedkv."""

import json
import sys
from pathlib import Path

from pagedkv import run_scenario


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be non-empty string"
    nb = payload.get("num_blocks")
    bs = payload.get("block_size")
    if not _is_strict_int(nb) or nb <= 0 or not _is_strict_int(bs) or bs <= 0:
        return "num_blocks and block_size must be positive ints"
    if "enable_prefix_caching" in payload and not isinstance(payload["enable_prefix_caching"], bool):
        return "enable_prefix_caching must be bool"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op == "allocate":
            if not isinstance(item.get("seq_id"), str) or not item["seq_id"].strip():
                return f"operations[{i}].seq_id invalid"
            toks = item.get("tokens")
            if not isinstance(toks, list) or not all(_is_strict_int(t) for t in toks):
                return f"operations[{i}].tokens must be list of ints"
        elif op == "append":
            if not isinstance(item.get("seq_id"), str) or not item["seq_id"].strip():
                return f"operations[{i}].seq_id invalid"
            if not _is_strict_int(item.get("token")):
                return f"operations[{i}].token must be int"
        elif op == "fork":
            for k in ("src_seq_id", "dst_seq_id"):
                if not isinstance(item.get(k), str) or not item[k].strip():
                    return f"operations[{i}].{k} invalid"
        elif op in ("free", "swap_out", "swap_in"):
            if not isinstance(item.get("seq_id"), str) or not item["seq_id"].strip():
                return f"operations[{i}].seq_id invalid"
        elif op == "inspect":
            pass
        else:
            return f"operations[{i}].op unknown"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: pagedkv_check.py <input1.json> [input2.json ...]\n")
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
                payload["num_blocks"],
                payload["block_size"],
                payload.get("enable_prefix_caching", False),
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
