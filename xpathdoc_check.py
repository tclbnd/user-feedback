import argparse
import json
from pathlib import Path

from xpathdoc.engine import run

def main():
    parser = argparse.ArgumentParser(description="Evaluate XPath 1.0 queries on a JSON DOM.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = run(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        report = {"results": [], "error": "INVALID_FIXTURE"}
    print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    return int(report["error"] is not None)

if __name__ == "__main__":
    raise SystemExit(main())
