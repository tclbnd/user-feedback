import argparse
import json
from pathlib import Path

from conformal.engine import reject_constant, run


def main():
    parser = argparse.ArgumentParser(description="Calibrate and audit offline predictions.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = json.loads(args.fixture.read_text(encoding="utf-8"), parse_constant=reject_constant)
        response = run(data)
        print(json.dumps(response, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        response = {"error": "INVALID_FIXTURE"}
        print(json.dumps(response))
    return int(response["error"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
