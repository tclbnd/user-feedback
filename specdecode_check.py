#!/usr/bin/env python3
"""CLI entrypoint for specdecode."""

import json
import math
import sys
from pathlib import Path

from specdecode import run_operations


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be a non-empty string"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be a non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be an object"
        if item.get("op") != "simulate":
            return f"operations[{i}].op must be 'simulate'"
        cfg = item.get("config")
        if not isinstance(cfg, dict):
            return f"operations[{i}].config must be an object"
        v = cfg.get("vocab_size")
        if not _is_strict_int(v) or v <= 0:
            return f"operations[{i}].config.vocab_size invalid"
        temp = cfg.get("temperature")
        if not _is_finite_num(temp) or temp < 0:
            return f"operations[{i}].config.temperature invalid"
        tk = cfg.get("top_k")
        if tk is not None and (not _is_strict_int(tk) or tk <= 0):
            return f"operations[{i}].config.top_k invalid"
        tp = cfg.get("top_p")
        if tp is not None and (not _is_finite_num(tp) or tp <= 0 or tp > 1):
            return f"operations[{i}].config.top_p invalid"
        eos = cfg.get("eos_token_id")
        if eos is not None and (not _is_strict_int(eos) or eos < 0 or eos >= v):
            return f"operations[{i}].config.eos_token_id invalid"
        for field in ("max_new_tokens", "init_k", "min_k", "max_k", "grow_step", "shrink_step"):
            fv = cfg.get(field)
            if not _is_strict_int(fv) or fv <= 0:
                return f"operations[{i}].config.{field} invalid"
        if not (cfg["min_k"] <= cfg["init_k"] <= cfg["max_k"]):
            return f"operations[{i}].config k bounds invalid"
        for field in ("low_threshold", "ema_alpha"):
            fv = cfg.get(field)
            if not _is_finite_num(fv) or fv < 0 or fv > 1:
                return f"operations[{i}].config.{field} invalid"

        steps = item.get("steps")
        if not isinstance(steps, list) or not steps:
            return f"operations[{i}].steps must be a non-empty list"
        for s_idx, st in enumerate(steps):
            if not isinstance(st, dict):
                return f"operations[{i}].steps[{s_idx}] must be an object"
            dt = st.get("draft_tokens")
            dl = st.get("draft_logits")
            tl = st.get("target_logits")
            ua = st.get("u_accept")
            us = st.get("u_sample")
            if not isinstance(dt, list) or not dt or not all(_is_strict_int(x) and 0 <= x < v for x in dt):
                return f"operations[{i}].steps[{s_idx}].draft_tokens invalid"
            k = len(dt)
            if not isinstance(dl, list) or len(dl) != k:
                return f"operations[{i}].steps[{s_idx}].draft_logits length mismatch"
            if not isinstance(tl, list) or len(tl) != k + 1:
                return f"operations[{i}].steps[{s_idx}].target_logits length mismatch"
            for row in dl + tl:
                if not isinstance(row, list) or len(row) != v or not all(_is_finite_num(x) for x in row):
                    return f"operations[{i}].steps[{s_idx}] logits row invalid"
            if not isinstance(ua, list) or len(ua) != k or not all(_is_finite_num(x) and 0 <= x < 1 for x in ua):
                return f"operations[{i}].steps[{s_idx}].u_accept invalid"
            if not _is_finite_num(us) or not (0 <= us < 1):
                return f"operations[{i}].steps[{s_idx}].u_sample invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: specdecode_check.py <input1.json> [input2.json ...]\n")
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
            results = run_operations(payload["operations"])
            reports.append({"name": payload["name"], "valid": True, "error": None, "results": results})
        except Exception as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else p.stem
            reports.append({"name": name, "valid": False, "error": str(exc), "results": []})

    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 1 if any_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
