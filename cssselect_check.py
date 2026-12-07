import argparse
import json
from pathlib import Path

from cssselect import SelectorError, fail, select, specificity


def run_item(item):
    op = item.get("op") if isinstance(item, dict) else None
    if op == "select":
        return {"matches": select(item.get("selector"), item.get("document"))}
    if op == "specificity":
        return {"specificity": [list(s) for s in specificity(item.get("selector"))]}
    fail("INVALID_ITEM")


def evaluate(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("items"), list):
        fail("INVALID_FIXTURE")
    results = []
    for item in fixture["items"]:
        try:
            results.append(run_item(item))
        except SelectorError as exc:
            results.append({"error": str(exc)})
    return {"results": results}


def main():
    parser = argparse.ArgumentParser(description="Selector matching and specificity checks.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="print compact JSON")
    args = parser.parse_args()
    try:
        result, code = evaluate(json.loads(args.fixture.read_text(encoding="utf-8"))), 0
    except SelectorError as exc:
        result, code = {"error": str(exc)}, 1
    except (OSError, ValueError):
        result, code = {"error": "INVALID_FIXTURE"}, 1
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
