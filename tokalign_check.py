#!/usr/bin/env python3
"""CLI entrypoint for tokalign."""

import json
import sys
from pathlib import Path

from tokalign import run_scenario


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be non-empty string"
    vocab = payload.get("vocab")
    if not isinstance(vocab, list) or not vocab or not all(isinstance(v, str) and v for v in vocab):
        return "vocab must be non-empty list of strings"
    if "continuing_prefix" in payload and not isinstance(payload["continuing_prefix"], str):
        return "continuing_prefix must be string"
    if "unk_token" in payload and (not isinstance(payload["unk_token"], str) or not payload["unk_token"]):
        return "unk_token must be non-empty string"
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op not in ("tokenize", "align_entities", "decode_tags"):
            return f"operations[{i}].op unknown"
        if not isinstance(item.get("text"), str):
            return f"operations[{i}].text must be string"
        if op in ("tokenize", "align_entities"):
            for bk in ("nfkc", "strip_accents", "lowercase", "add_special_tokens"):
                if bk in item and not isinstance(item[bk], bool):
                    return f"operations[{i}].{bk} must be bool"
        if op == "align_entities":
            if item.get("scheme") not in ("BIO", "BIOES"):
                return f"operations[{i}].scheme invalid"
            if item.get("overlap_policy", "strict") not in ("strict", "partial"):
                return f"operations[{i}].overlap_policy invalid"
            ents = item.get("entities")
            if not isinstance(ents, list):
                return f"operations[{i}].entities must be list"
            for j, e in enumerate(ents):
                if not isinstance(e, dict) or not _is_strict_int(e.get("start")) or not _is_strict_int(e.get("end")):
                    return f"operations[{i}].entities[{j}] invalid span"
                if not isinstance(e.get("label"), str) or not e["label"].strip():
                    return f"operations[{i}].entities[{j}].label invalid"
        if op == "decode_tags":
            if item.get("scheme") not in ("BIO", "BIOES"):
                return f"operations[{i}].scheme invalid"
            offs = item.get("offsets")
            tags = item.get("tags")
            if not isinstance(offs, list) or not isinstance(tags, list) or len(offs) != len(tags):
                return f"operations[{i}].offsets/tags length mismatch"
            for j, o in enumerate(offs):
                if not isinstance(o, list) or len(o) != 2 or not _is_strict_int(o[0]) or not _is_strict_int(o[1]) or o[0] < 0 or o[1] < o[0]:
                    return f"operations[{i}].offsets[{j}] invalid"
            if not all(isinstance(t, str) for t in tags):
                return f"operations[{i}].tags must be strings"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: tokalign_check.py <input1.json> [input2.json ...]\n")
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
                payload["vocab"],
                payload.get("continuing_prefix", "##"),
                payload.get("unk_token", "[UNK]"),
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
