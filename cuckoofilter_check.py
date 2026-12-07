"""Replay a filter operation fixture and print the resulting table as JSON."""
import argparse
import json
from pathlib import Path

from cuckoofilter import ErrorCode, FilterError, evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = json.loads(args.fixture.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(json.dumps({"error": ErrorCode.INVALID_FIXTURE.value}))
        return 1
    try:
        result = evaluate(data)
    except FilterError as exc:
        print(json.dumps({"error": exc.code.value}))
        return 1
    print(json.dumps(result, allow_nan=False, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
