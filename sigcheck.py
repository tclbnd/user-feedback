#!/usr/bin/env python3
"""CLI entrypoint for RFC 9421 HTTP message signature verification."""

import json
import sys
from pathlib import Path

from httpsig import verify_case


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("Usage: python3 -B sigcheck.py <case.json> [...]\n")
        return 2
    outputs = []
    for raw_path in args:
        path = Path(raw_path)
        case = json.loads(path.read_text(encoding="utf-8"))
        if not case.get("name"):
            case["name"] = path.stem
        outputs.append(verify_case(case))
    sys.stdout.write(json.dumps(outputs, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
