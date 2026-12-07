#!/usr/bin/env python3
"""Command line entry for agentocc."""
import json
import sys
from pathlib import Path

from agentocc import BoardError, evaluate_case

RESULT_FIELDS = ("results", "lease", "fencing_token", "version", "doc")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: python3 -B agentocc_check.py <input.json> [...]", file=sys.stderr)
        return 2
    reports = []
    for raw in args:
        path = Path(raw)
        payload = None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            report = {"file": path.name, **evaluate_case(payload)}
        except (BoardError, ValueError, KeyError, TypeError, OSError) as exc:
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else path.stem
            report = {"file": path.name, "name": name, "valid": False, "error": str(exc) or type(exc).__name__}
            report.update({k: None for k in RESULT_FIELDS})
        reports.append(report)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0 if all(r["valid"] for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
