#!/usr/bin/env python3
"""CLI entrypoint for beamsearch."""

import json
import math
import sys
from pathlib import Path

from beamsearch import run_operations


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
        if item.get("op") != "decode":
            return f"operations[{i}].op must be 'decode'"
        cfg = item.get("config")
        if not isinstance(cfg, dict):
            return f"operations[{i}].config must be an object"
        v = cfg.get("vocab_size")
        if not _is_strict_int(v) or v < 2:
            return f"operations[{i}].config.vocab_size invalid"
        bos = cfg.get("bos_token_id")
        eos = cfg.get("eos_token_id")
        if not _is_strict_int(bos) or not (0 <= bos < v):
            return f"operations[{i}].config.bos_token_id invalid"
        if not _is_strict_int(eos) or not (0 <= eos < v):
            return f"operations[{i}].config.eos_token_id invalid"
        nb = cfg.get("num_beams")
        ng = cfg.get("num_beam_groups", 1)
        if not _is_strict_int(nb) or nb < 1:
            return f"operations[{i}].config.num_beams invalid"
        if not _is_strict_int(ng) or ng < 1 or nb % ng != 0:
            return f"operations[{i}].config.num_beam_groups invalid"
        nr = cfg.get("num_return_sequences")
        if not _is_strict_int(nr) or not (1 <= nr <= nb):
            return f"operations[{i}].config.num_return_sequences invalid"
        mx = cfg.get("max_new_tokens")
        mn = cfg.get("min_new_tokens", 0)
        if not _is_strict_int(mx) or mx < 1:
            return f"operations[{i}].config.max_new_tokens invalid"
        if not _is_strict_int(mn) or not (0 <= mn <= mx):
            return f"operations[{i}].config.min_new_tokens invalid"
        nrg = cfg.get("no_repeat_ngram_size", 0)
        if not _is_strict_int(nrg) or (nrg != 0 and nrg < 2):
            return f"operations[{i}].config.no_repeat_ngram_size invalid"
        lp = cfg.get("length_penalty", 1.0)
        dp = cfg.get("diversity_penalty", 0.0)
        if not _is_finite_num(lp) or lp < 0:
            return f"operations[{i}].config.length_penalty invalid"
        if not _is_finite_num(dp) or dp < 0:
            return f"operations[{i}].config.diversity_penalty invalid"
        es = cfg.get("early_stopping", True)
        if not isinstance(es, bool):
            return f"operations[{i}].config.early_stopping must be a boolean"

        pl = item.get("prefix_logits")
        dl = item.get("default_logits")
        if not isinstance(pl, dict):
            return f"operations[{i}].prefix_logits must be an object"
        for k, row in pl.items():
            if not isinstance(k, str) or not isinstance(row, list) or len(row) != v or not all(_is_finite_num(x) for x in row):
                return f"operations[{i}].prefix_logits[{k}] invalid"
        if not isinstance(dl, list) or len(dl) != v or not all(_is_finite_num(x) for x in dl):
            return f"operations[{i}].default_logits invalid"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: beamsearch_check.py <input1.json> [input2.json ...]\n")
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
