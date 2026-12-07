import argparse
import json
from pathlib import Path

from hessianbin import FixtureError, solve


def reject_constant(token):
    raise ValueError(f"Invalid JSON literal: {token}")


def main():
    parser = argparse.ArgumentParser(description="Replay a hessianbin fixture.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit JSON (default)")
    args = parser.parse_args()
    try:
        data = json.loads(args.fixture.read_text(encoding="utf-8"), parse_constant=reject_constant)
    except (OSError, ValueError, RecursionError):
        print('{"error":"INVALID_FIXTURE"}')
        return 1
    try:
        result = solve(data)
    except FixtureError as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
