"""Audit one offline statement export."""

import argparse
import json
import sys
from pathlib import Path

from mt940 import FormatError, audit

# Multi-line remittance text may contain non-ASCII characters; make sure the
# JSON report is emitted as UTF-8 even when stdout is a pipe or redirected.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("statement", type=Path)
    args = parser.parse_args()
    try:
        text = args.statement.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        print('{"error":"input"}')
        return 1
    try:
        response = audit(text)
    except FormatError as exc:
        print(json.dumps({"error": "format", "line": exc.line}))
        return 1
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
