"""Read a UTF-8 fixture and emit its JSON replay result."""
import argparse
import json
import sys
from pathlib import Path

from loraserve import evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit JSON (also the default)")
    args = parser.parse_args()
    try:
        data = json.loads(args.fixture.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = {"error": {"code": "BAD_FIXTURE"}}
    else:
        result = evaluate(data)
    print(json.dumps(result, sort_keys=True))
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main())
