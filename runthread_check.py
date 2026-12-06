#!/usr/bin/env python3
import json
import sys
from pathlib import Path

from runthread.engine import read_report


def main(argv=None):
    paths = sys.argv[1:] if argv is None else argv
    if not paths:
        print("usage: python3 -B runthread_check.py <input.json> [...]", file=sys.stderr)
        return 2
    reports = [read_report(Path(path)) for path in paths]
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return int(any(not report["valid"] for report in reports))


if __name__ == "__main__":
    sys.exit(main())
