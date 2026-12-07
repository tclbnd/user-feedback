"""Command line entry point for offline SPARQL."""
import argparse
import json
from pathlib import Path
from sparqlbg import QueryError, evaluate

def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        report = evaluate(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError) as error:
        code = str(error) if isinstance(error, QueryError) else "BAD_FIXTURE"
        report = {"error": {"code": code}}
    print(json.dumps(report))
    return int("error" in report)
if __name__ == "__main__":
    raise SystemExit(main())
