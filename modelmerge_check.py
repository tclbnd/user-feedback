"""Command line entry: python3 -B modelmerge_check.py [--json] <fixture.json>."""
import json
import sys

from modelmerge import evaluate


def main(argv):
    args = [a for a in argv if a != "--json"]
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: modelmerge_check.py [--json] <fixture.json>", file=sys.stderr)
        return 2
    try:
        with open(args[0], encoding="utf-8") as fh:
            result = evaluate(json.load(fh))
    except (OSError, UnicodeDecodeError, ValueError):
        print(json.dumps({"error": {"code": "BAD_FIXTURE"}}))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
