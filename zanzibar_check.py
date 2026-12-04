#!/usr/bin/env python3
"""CLI entrypoint for zanzibar."""

import json
import sys
from pathlib import Path

from zanzibar import run_scenario


def _is_strict_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _valid_ref(s, allow_wildcard=False, allow_userset=False):
    if not isinstance(s, str) or ":" not in s:
        return False
    if "#" in s:
        if not allow_userset:
            return False
        obj, rel = s.split("#", 1)
        return bool(rel) and _valid_ref(obj, allow_wildcard=False, allow_userset=False)
    t, i = s.split(":", 1)
    if not t or not i or ":" in i:
        return False
    if i == "*" and not allow_wildcard:
        return False
    return True


def _check_rewrite(node, label):
    if not isinstance(node, dict):
        return f"{label} must be dict"
    op = node.get("op")
    if op == "this":
        return None
    if op == "computed_userset":
        if not isinstance(node.get("relation"), str) or not node["relation"]:
            return f"{label}.relation invalid"
        return None
    if op == "tuple_to_userset":
        if not isinstance(node.get("tupleset"), str) or not node["tupleset"] or not isinstance(node.get("computed_userset"), str) or not node["computed_userset"]:
            return f"{label} tuple_to_userset invalid"
        return None
    if op in ("union", "intersection"):
        ch = node.get("children")
        if not isinstance(ch, list):
            return f"{label}.children must be list"
        for i, c in enumerate(ch):
            err = _check_rewrite(c, f"{label}.children[{i}]")
            if err:
                return err
        return None
    if op == "exclusion":
        e1 = _check_rewrite(node.get("base"), f"{label}.base")
        if e1:
            return e1
        return _check_rewrite(node.get("subtract"), f"{label}.subtract")
    return f"{label}.op unknown"


def _check_tuple(t, label):
    if not isinstance(t, dict):
        return f"{label} must be object"
    if not _valid_ref(t.get("object")):
        return f"{label}.object invalid"
    if not isinstance(t.get("relation"), str) or not t["relation"]:
        return f"{label}.relation invalid"
    if not _valid_ref(t.get("subject"), allow_wildcard=True, allow_userset=True):
        return f"{label}.subject invalid"
    return None


def validate_payload(payload):
    if not isinstance(payload, dict):
        return "root must be an object"
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return "name must be non-empty string"
    ns = payload.get("namespaces")
    if not isinstance(ns, dict) or not ns:
        return "namespaces must be non-empty dict"
    for nt, rels in ns.items():
        if not isinstance(nt, str) or not nt or not isinstance(rels, dict):
            return f"namespaces[{nt}] invalid"
        for rk, rnode in rels.items():
            if not isinstance(rk, str) or not rk:
                return f"namespaces[{nt}] relation name invalid"
            err = _check_rewrite(rnode, f"namespaces[{nt}][{rk}]")
            if err:
                return err
    if "max_depth" in payload:
        md = payload["max_depth"]
        if not _is_strict_int(md) or md <= 0:
            return "max_depth must be positive int"
    tups = payload.get("tuples", [])
    if not isinstance(tups, list):
        return "tuples must be list"
    for ti, t in enumerate(tups):
        err = _check_tuple(t, f"tuples[{ti}]")
        if err:
            return err
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        return "operations must be non-empty list"
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            return f"operations[{i}] must be object"
        op = item.get("op")
        if op in ("write", "delete"):
            err = _check_tuple(item.get("tuple"), f"operations[{i}].tuple")
            if err:
                return err
        elif op == "check":
            if not _valid_ref(item.get("object")) or not isinstance(item.get("relation"), str) or not item["relation"] or not _valid_ref(item.get("subject")):
                return f"operations[{i}] check invalid"
        elif op == "list_objects":
            if not isinstance(item.get("object_type"), str) or not item["object_type"] or not isinstance(item.get("relation"), str) or not item["relation"] or not _valid_ref(item.get("subject")):
                return f"operations[{i}] list_objects invalid"
        else:
            return f"operations[{i}].op unknown"
    return None


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("usage: zanzibar_check.py <input1.json> [input2.json ...]\n")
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
                payload["namespaces"],
                payload.get("tuples", []),
                payload.get("max_depth", 16),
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
