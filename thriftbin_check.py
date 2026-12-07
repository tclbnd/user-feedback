import argparse
import json
from pathlib import Path

from thriftbin import replay


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
        report = replay(fixture)
    except (OSError, ValueError):
        report = {"error": "INVALID_FIXTURE"}
    print(json.dumps(report))
    return int(report["error"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
