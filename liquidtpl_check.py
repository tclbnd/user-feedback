"""Render a JSON fixture and print a one-line JSON result."""
import argparse
import json
from pathlib import Path

from liquidtpl import LiquidError, render


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
        source = fixture["template"]
        context = fixture.get("context", {})
        limit = fixture.get("max_iterations", 50)
        if not isinstance(source, str) or not isinstance(context, dict) or type(limit) is not int or limit < 0:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        result = {"error": {"code": "BAD_FIXTURE"}}
    else:
        try:
            result = {"rendered": render(source, context, limit)}
        except LiquidError as exc:
            result = {"error": {"code": exc.code}}
    print(json.dumps(result, ensure_ascii=True))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
