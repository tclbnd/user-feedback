#!/usr/bin/env python3
"""Command line entry for modelroute."""
import json
import sys
from pathlib import Path

from modelroute import CaseError, evaluate_case


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: python3 -B modelroute_check.py <input.json> [...]", file=sys.stderr)
        return 2
    reports = []
    failed = False
    for raw in args:
        path = Path(raw)
        payload = None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            report = {"file": path.name, **evaluate_case(payload)}
        except (CaseError, ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as exc:
            failed = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else path.stem
            report = {"file": path.name, "name": name, "valid": False, "error": str(exc) or type(exc).__name__,
                      "decisions": None, "transitions": None, "backends": None, "tenants": None}
        reports.append(report)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
