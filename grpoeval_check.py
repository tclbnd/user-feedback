#!/usr/bin/env python3
"""Command line entry for grpoeval."""
import json
import sys
from pathlib import Path

from grpoeval import GrpoEvalError, evaluate


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if "--json" in args:
        args.remove("--json")
    if len(args) != 1:
        print("usage: python3 -B grpoeval_check.py [--json] <fixture.json>", file=sys.stderr)
        return 2
    try:
        doc = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
        result = {"error": "INVALID_FIXTURE"}
    else:
        try:
            result = evaluate(doc)
        except GrpoEvalError as exc:
            result = {"error": exc.code}
        except (OverflowError, ZeroDivisionError, ValueError, TypeError):
            result = {"error": "NUMERIC_ERROR"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("error") is None else 1


if __name__ == "__main__":
    sys.exit(main())
