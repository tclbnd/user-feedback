"""CLI for deterministic saga replay."""
import json
import sys

from sagaflow import run_file


def main(argv):
    paths = [arg for arg in argv if arg != "--json"]
    if len(paths) != 1:
        print("usage: python3 -B sagaflow_check.py [--json] fixture.json", file=sys.stderr)
        return 2
    report = run_file(paths[0])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["error"] is not None)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
