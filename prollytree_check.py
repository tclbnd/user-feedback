"""Replay snapshot operations from a UTF-8 JSON file."""

import argparse
import json
from pathlib import Path

from prollytree import Store, build, diff, items, merge


def describe(ref):
    return {"root": ref.digest, "height": ref.level + 1, "size": ref.size}


def replay(operations):
    store, refs, results = Store(), {}, []
    for op in operations:
        kind = op["op"]
        if kind == "build":
            root = refs[op["name"]] = build(store, op["pairs"])
            results.append(describe(root))
        elif kind == "read":
            results.append({"items": list(items(store, refs[op["name"]]))})
        elif kind == "diff":
            results.append(diff(store, refs[op["left"]], store, refs[op["right"]]))
        elif kind == "merge":
            root, conflicts = merge(store, *(refs[op[field]] for field in ("base", "left", "right")))
            refs[op["name"]] = root
            results.append(dict(describe(root), conflicts=conflicts))
        else:
            raise ValueError("operation")
    return {"results": results, "stored": len(store.nodes)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        report = replay(json.loads(args.file.read_text(encoding="utf-8"))["ops"])
    except (OSError, ValueError, KeyError, TypeError):
        print('{"error":"INPUT"}')
        return 1
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
