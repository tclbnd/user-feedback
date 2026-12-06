"""Run the sparse retrieval index against a UTF-8 fixture."""
import argparse
import json
from decimal import Decimal
from pathlib import Path

from wandindex.engine import InputError, run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        fixture = json.loads(args.fixture.read_text(encoding="utf-8"),
                             parse_float=Decimal, parse_constant=Decimal)
        report = run(fixture)
    except InputError as exc:
        report = {"results": [], "error": str(exc)}
    except (OSError, ValueError, RecursionError):
        report = {"results": [], "error": "INVALID_FIXTURE"}
    print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    return int(report["error"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
