"""Read one replay fixture and emit its JSON report."""

import argparse
import json
from pathlib import Path

from hllsketch import SketchError, evaluate


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        report = evaluate(json.loads(args.fixture.read_text(encoding="utf-8")))
    except SketchError as exc:
        report = {"error": {"code": str(exc)}}
    except (OSError, ValueError, RecursionError):
        report = {"error": {"code": "BAD_FIXTURE"}}
    print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    return int("error" in report)


if __name__ == "__main__":
    raise SystemExit(main())
