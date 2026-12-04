#!/usr/bin/env python3
"""CLI entrypoint for tokenbudget."""
import json
import sys
from pathlib import Path

from tokenbudget import BudgetSchemaError, evaluate_case


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: python3 -B tokenbudget_check.py <case.json> [...]", file=sys.stderr)
        return 2
    reports = []
    any_invalid = False
    for raw in args:
        p = Path(raw)
        payload = None
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            rep = {"file": p.name, **evaluate_case(payload)}
        except (BudgetSchemaError, ValueError, KeyError, TypeError, OSError) as exc:
            any_invalid = True
            name = payload.get("name") if isinstance(payload, dict) else p.stem
            rep = {"file": p.name, "name": name, "valid": False, "results": None, "error": str(exc)}
        reports.append(rep)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 1 if any_invalid else 0


if __name__ == "__main__":
    sys.exit(main())
