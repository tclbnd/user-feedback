"""Return character counts and positions for an editing preview."""

import argparse
import json
import unicodedata
from pathlib import Path


class PreviewError(ValueError):
    pass


def read_spans(text):
    if not isinstance(text, str):
        raise PreviewError("INVALID_TEXT")
    spans = []
    offset = 0
    for index, character in enumerate(text):
        if unicodedata.category(character) == "Cs":
            raise PreviewError("SURROGATE")
        end = offset + len(character.encode("utf-8"))
        spans.append({
            "text": character,
            "cp_start": index,
            "cp_end": index + 1,
            "byte_start": offset,
            "byte_end": end,
        })
        offset = end
    return spans


def perform(spans, operation):
    if not isinstance(operation, dict):
        raise PreviewError("INVALID_OP")
    op = operation.get("op")
    if op == "split":
        return {"op": op, "clusters": spans}
    if op == "count":
        return {"op": op, "count": len(spans)}
    raise PreviewError("INVALID_OP")


def replay(request):
    if not isinstance(request, dict) or not isinstance(request.get("operations"), list):
        raise PreviewError("BAD_FIXTURE")
    spans = read_spans(request.get("text"))
    results = []
    for operation in request["operations"]:
        results.append(perform(spans, operation))
    return {"results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit the JSON report")
    args = parser.parse_args()
    try:
        report = replay(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError):
        report = {"error": {"code": "BAD_FIXTURE"}}
    except PreviewError as error:
        report = {"error": {"code": str(error)}}
    print(json.dumps(report))
    return int("error" in report)
