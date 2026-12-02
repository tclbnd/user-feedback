#!/usr/bin/env python3
"""CLI for JSON Schema Draft 2020-12 structured output validator."""
import json
import sys
from pathlib import Path

from schema2020 import evaluate_case


def main(argv):
    if not argv:
        print("Usage: python3 -B schema_check.py <case.json> [more_cases.json ...]", file=sys.stderr)
        return 2
    reports, all_ok = [], True
    for raw in argv:
        p = Path(raw)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            reports.append({"name": p.stem, "schema_valid": False, "error": f"read error: {exc}", "total": 0, "valid_count": 0, "results": []})
            all_ok = False
            continue
        rep = evaluate_case(data, default_name=p.stem)
        reports.append(rep)
        if not rep["schema_valid"] or rep["valid_count"] != rep["total"]:
            all_ok = False
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
