#!/usr/bin/env python3
"""CLI entrypoint for cfgmask."""

import json
import sys
from pathlib import Path

from cfgmask import run_operations


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _validate_grammar(start, rules, label):
    if not isinstance(start, str) or not start.strip():
        return f"{label}.start must be a non-empty string"
    if not isinstance(rules, dict) or not rules:
        return f"{label}.rules must be a non-empty object"
    for nt, prods in rules.items():
        if not isinstance(nt, str) or not nt.strip():
            return f"{label}.rules nonterminal key invalid"
        if not isinstance(prods, list) or not prods:
            return f"{label}.rules[{nt}] must be a non-empty list of productions"
        for p_idx, prod in enumerate(prods):
            if not isinstance(prod, list):
                return f"{label}.rules[{nt}][{p_idx}] must be a list"
            for s_idx, sym in enumerate(prod):
                if not isinstance(sym, dict) or len(sym) != 1:
                    return f"{label}.rules[{nt}][{p_idx}][{s_idx}] must be single-key object"
                k = next(iter(sym))
                v = sym[k]
                if k == "nt":
                    if not isinstance(v, str) or not v.strip():
                        return f"{label}.rules[{nt}][{p_idx}][{s_idx}].nt invalid"
                elif k == "lit":
                    if not isinstance(v, str) or not v:
                        return f"{label}.rules[{nt}][{p_idx}][{s_idx}].lit must be non-empty string"
                elif k == "charset":
                    if not isinstance(v, str) or not v:
                        return f"{label}.rules[{nt}][{p_idx}][{s_idx}].charset must be non-empty string"
                else:
                    return f"{label}.rules[{nt}][{p_idx}][{s_idx}] unknown symbol key {k}"
    return None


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
        op = item.get("op")
        if op not in ("audit_grammar", "mask"):
            return f"operations[{i}].op must be 'audit_grammar' or 'mask'"
        err = _validate_grammar(item.get("start"), item.get("rules"), f"operations[{i}]")
        if err:
            return err
        if op == "mask":
            if not isinstance(item.get("prefix"), str):
                return f"operations[{i}].prefix must be a string"
            vocab = item.get("vocab")
            if not isinstance(vocab, list) or not vocab:
                return f"operations[{i}].vocab must be a non-empty list"
            seen_ids = set()
            for j, tok in enumerate(vocab):
                if not isinstance(tok, dict):
                    return f"operations[{i}].vocab[{j}] must be an object"
                tid = tok.get("id")
                if not _is_strict_int(tid) or tid < 0 or tid in seen_ids:
                    return f"operations[{i}].vocab[{j}].id must be unique non-negative integer"
                seen_ids.add(tid)
                if not isinstance(tok.get("text"), str):
                    return f"operations[{i}].vocab[{j}].text must be a string"
                if "is_eos" in tok and not isinstance(tok["is_eos"], bool):
                    return f"operations[{i}].vocab[{j}].is_eos must be boolean"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: cfgmask_check.py <input1.json> [input2.json ...]\n")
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
