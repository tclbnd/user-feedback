"""Replay a TrueSkill evaluation fixture."""

import argparse
import json
from pathlib import Path

from trueskillx import RatingError, replay


def check(path):
    try:
        fixture = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return 1, {"error": "INVALID_FIXTURE"}
    try:
        return 0, replay(fixture)
    except RatingError as exc:
        return 1, {"error": str(exc)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit the JSON report (default)")
    args = parser.parse_args()
    status, result = check(args.fixture)
    print(json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
