"""Command line entry: python3 -B hippoppr_check.py [--json] <fixture.json>."""
import json
import sys

from hippoppr import run_file

if __name__ == "__main__":
    paths = [arg for arg in sys.argv[1:] if arg != "--json"]
    if len(paths) != 1:
        print("usage: python3 -B hippoppr_check.py [--json] <fixture.json>", file=sys.stderr)
        sys.exit(2)
    report = run_file(paths[0])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report.get("error") is None else 1)
