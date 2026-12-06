"""Read a state machine fixture and print the replay report."""
import argparse
import json
from pathlib import Path

from scxmlrun.engine import replay


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
        report = replay(fixture)
    except (OSError, ValueError, RecursionError):
        report = {"steps": [], "trace": [], "error": "INVALID_FIXTURE"}
    print(json.dumps(report))
    return int(report["error"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
