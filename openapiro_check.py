#!/usr/bin/env python3
"""Command line entry for openapiro."""
import argparse
import json
import sys
from pathlib import Path

from openapiro import CaseError, evaluate_case


def build_reports(files):
    reports = []
    failed = False
    for raw in files:
        path = Path(raw)
        payload = None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            report = {"file": path.name, **evaluate_case(payload)}
        except (CaseError, ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as exc:
            failed = True
            name = payload.get("name") if isinstance(payload, dict) and isinstance(payload.get("name"), str) else path.stem
            report = {"file": path.name, "name": name, "valid": False, "error": str(exc) or type(exc).__name__,
                      "requests": None, "serialized": None}
        reports.append(report)
    return reports, failed


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="openapiro_check.py",
        description="Replay requests against OpenAPI 3.1.1 descriptions and check parameter serialization.")
    parser.add_argument("inputs", nargs="+", metavar="input.json", help="case file(s) using the same description")
    parser.add_argument("-o", "--out", metavar="FILE",
                        help="also write the JSON report array to FILE (deterministic replay evidence)")
    args = parser.parse_args(argv)
    reports, failed = build_reports(args.inputs)
    text = json.dumps(reports, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
