"""Read one UTF-8 JSON file and print a diagnostic report."""

import argparse
import json
from pathlib import Path

from absorbmc import evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        document = json.loads(args.fixture.read_text(encoding="utf-8"))
        output = json.dumps(evaluate(document), ensure_ascii=False, allow_nan=False)
    except (OSError, ValueError, ArithmeticError) as error:
        print(json.dumps({"error": {"code": getattr(error, "code", "BAD_INPUT")}},
                         separators=(",", ":")))
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
