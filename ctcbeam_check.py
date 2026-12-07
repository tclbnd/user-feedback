#!/usr/bin/env python3
import json
import sys
from pathlib import Path

from ctcbeam import run_scenario


def read_report(path):
    report = {"name": path.stem, "valid": False, "error": None, "results": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        report["name"] = payload["name"]
        report["results"] = run_scenario(
            payload["vocab"], payload.get("blank_id", 0), payload["operations"]
        )
        report["valid"] = True
    except (OSError, ValueError, TypeError, LookupError, ArithmeticError) as exc:
        report["error"] = str(exc)
    return report


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: ctcbeam_check.py <input.json> [input.json ...]", file=sys.stderr)
        return 2
    reports = [read_report(Path(arg)) for arg in args]
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0 if all(report["valid"] for report in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
