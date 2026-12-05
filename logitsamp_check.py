#!/usr/bin/env python3
"""CLI entrypoint for logitsamp."""
import json
import math
import sys
from pathlib import Path

from logitsamp import run_scenario


def _is_num(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _is_int(v):
    return not isinstance(v, bool) and isinstance(v, int)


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
        if op == "process_logits":
            lgs = item.get("logits")
            if not isinstance(lgs, list) or not lgs or not all(_is_num(x) for x in lgs):
                return f"operations[{i}].logits invalid"
            if "generated_ids" in item and item["generated_ids"] is not None:
                gids = item["generated_ids"]
                if not isinstance(gids, list) or not all(_is_int(x) for x in gids):
                    return f"operations[{i}].generated_ids invalid"
            rp = item.get("repetition_penalty", 1.0)
            if not _is_num(rp) or rp <= 0:
                return f"operations[{i}].repetition_penalty invalid"
            for fk in ("frequency_penalty", "presence_penalty"):
                fv = item.get(fk, 0.0)
                if not _is_num(fv):
                    return f"operations[{i}].{fk} invalid"
            temp = item.get("temperature", 1.0)
            if not _is_num(temp) or temp < 0:
                return f"operations[{i}].temperature invalid"
            if "top_k" in item and item["top_k"] is not None:
                if not _is_int(item["top_k"]) or item["top_k"] < 1:
                    return f"operations[{i}].top_k invalid"
            for pk in ("top_p", "min_p"):
                if pk in item and item[pk] is not None:
                    pv = item[pk]
                    if not _is_num(pv) or not (0.0 < pv <= 1.0):
                        return f"operations[{i}].{pk} invalid"
            mtk = item.get("min_tokens_to_keep", 1)
            if not _is_int(mtk) or mtk < 1:
                return f"operations[{i}].min_tokens_to_keep invalid"
        elif op == "mirostat_v2":
            lgs = item.get("logits")
            if not isinstance(lgs, list) or not lgs or not all(_is_num(x) for x in lgs):
                return f"operations[{i}].logits invalid"
            tau = item.get("tau")
            eta = item.get("eta")
            if not _is_num(tau) or tau < 0 or not _is_num(eta) or eta <= 0:
                return f"operations[{i}].tau/eta invalid"
            if "mu" in item and item["mu"] is not None and not _is_num(item["mu"]):
                return f"operations[{i}].mu invalid"
            if "chosen_token_id" in item and item["chosen_token_id"] is not None:
                if not _is_int(item["chosen_token_id"]) or item["chosen_token_id"] < 0:
                    return f"operations[{i}].chosen_token_id invalid"
        else:
            return f"operations[{i}].op unsupported"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: logitsamp_check.py <input1.json> [input2.json ...]\n")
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
