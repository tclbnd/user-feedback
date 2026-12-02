#!/usr/bin/env python3
"""CLI entrypoint for RFC 7515/7519/7797 JWS/JWT policy verification."""
import json
import sys
from pathlib import Path

from jwsguard import verify_case


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("Usage: python3 -B jwt_verify.py <case.json> [more_cases.json ...]\n")
        return 2
    reports = []
    for raw_path in args:
        path = Path(raw_path)
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            reports.append({
                "name": path.stem,
                "valid": False,
                "passed": 0,
                "failed": 0,
                "error": f"failed to read JSON: {exc}",
                "results": [],
            })
            continue
        reports.append(verify_case(case, default_name=path.stem))
    sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
