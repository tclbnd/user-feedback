import argparse
import json
from pathlib import Path

from selector import evaluate


def main():
    parser = argparse.ArgumentParser(description="Match selectors against a DOM fixture")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        result = evaluate(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, KeyError):
        print('{"error":"BAD_FIXTURE"}')
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
