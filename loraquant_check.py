#!/usr/bin/env python3
import json
import math
import sys
from pathlib import Path

from loraquant import run_scenario


def read_report(path):
    report = {"name": path.stem, "valid": False, "error": None, "results": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        name = payload["name"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("expected a non-empty name")
        report["name"] = name
        operations = payload["operations"]
        if not isinstance(operations, list) or not operations:
            raise ValueError("expected a non-empty operations array")
        for operation in operations:
            if operation["scheme"] not in ("nf4", "int4_sym", "int4_asym"):
                raise ValueError("invalid scheme")
            size = operation["group_size"]
            if type(size) is not int or size <= 0:
                raise ValueError("invalid group_size")
            weight = operation["weight"]
            if not weight or not weight[0]:
                raise ValueError("empty weight")
            columns = len(weight[0])
            for row in weight:
                if len(row) != columns or not all(math.isfinite(value) for value in row):
                    raise ValueError("invalid weight matrix")
        report["results"] = run_scenario(operations)
    except (OSError, ValueError, TypeError, LookupError, ArithmeticError) as exc:
        report["error"] = str(exc)
    else:
        report["valid"] = True
    return report


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: loraquant_check.py <input.json> [input.json ...]", file=sys.stderr)
        return 2
    reports = [read_report(Path(arg)) for arg in args]
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0 if all(report["valid"] for report in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
