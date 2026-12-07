"""Replay a cache eviction fixture and print the per-step report as JSON."""

import json
import sys

from kvcacheh2o import run


def main(argv):
    args = [a for a in argv if a != "--json"]
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: kvcacheh2o_check.py [--json] <fixture.json>", file=sys.stderr)
        return 2
    try:
        with open(args[0], encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        report = {"valid": False, "error": "INVALID_FIXTURE"}
    else:
        report = run(doc)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
