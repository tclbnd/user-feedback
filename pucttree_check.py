"""Command line entry: python3 -B pucttree_check.py [--json] <fixture.json>."""
import json
import sys

from pucttree import run_file

USAGE = "usage: python3 -B pucttree_check.py [--json] <fixture.json>"


def main(argv):
    paths = [arg for arg in argv if arg != "--json"]
    if len(paths) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    report = run_file(paths[0])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("error") is None else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
