#!/usr/bin/env python3
import argparse
import json
from pathlib import Path

from rdfturtle import parse


def fixture(data):
    if not isinstance(data, dict) or set(data) != {"documents"}:
        return {"documents": [], "error": "INVALID_FIXTURE"}
    rows = data["documents"]
    if not isinstance(rows, list):
        return {"documents": [], "error": "INVALID_FIXTURE"}

    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or not {"id", "source"} <= row.keys()
                or row.keys() - {"id", "source", "base"}
                or not isinstance(row["id"], str) or not row["id"]
                or row["id"] in seen or not isinstance(row["source"], str)
                or ("base" in row and not isinstance(row["base"], str))):
            return {"documents": [], "error": "INVALID_FIXTURE"}
        seen.add(row["id"])

    results = []
    for row in rows:
        triples, diagnostics = parse(row["source"], row.get("base"))
        results.append({"id": row["id"], "triples": triples, "diagnostics": diagnostics})
    return {"documents": results, "error": None}


def main():
    parser = argparse.ArgumentParser(description="Render a Turtle fixture as JSON.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit JSON (the default)")
    args = parser.parse_args()
    try:
        report = fixture(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        report = {"documents": [], "error": "INVALID_FIXTURE"}
    print(json.dumps(report, indent=2))
    return int(report["error"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
