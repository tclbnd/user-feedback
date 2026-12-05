#!/usr/bin/env python3
"""CLI entry point for ometric."""
import json
import sys
from pathlib import Path

from ometric import evaluate_case


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("Usage: python3 -B ometric_check.py <case.json> [...]", file=sys.stderr)
        return 2
    reports = []
    all_valid = True
    for raw_path in args:
        path = Path(raw_path)
        stem = path.stem
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            reports.append({"name": stem, "valid": False, "error": f"invalid JSON: {exc}", "results": []})
            all_valid = False
            continue
        rep = evaluate_case(data, default_name=stem)
        reports.append(rep)
        if not rep.get("valid"):
            all_valid = False
    print(json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if all_valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
