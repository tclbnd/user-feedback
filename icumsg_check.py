#!/usr/bin/env python3
"""Replay ICU message formatting from a UTF-8 JSON fixture."""
import argparse
import json
import sys
from decimal import Decimal, DecimalException
from pathlib import Path

from icumsg import MessageError, evaluate


def bad_constant(token):
    raise ValueError(token)


def replay(payload):
    if not isinstance(payload, dict) or payload.keys() - {"locale", "cases"}:
        raise ValueError("fields")
    locale, cases = payload.get("locale", "en"), payload.get("cases")
    if not isinstance(locale, str) or not isinstance(cases, list) or not cases:
        raise ValueError("locale/cases")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or case.keys() - {"id", "pattern", "args", "locale"}:
            raise ValueError("fields")
        key = case.get("id")
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("id")
        if not isinstance(case.get("pattern"), str) or not isinstance(case.get("args"), (dict, list)):
            raise ValueError("pattern/args")
        if not isinstance(case.get("locale", locale), str):
            raise ValueError("locale")
        seen.add(key)
    results = []
    for case in cases:
        row = {"id": case["id"]}
        try:
            row.update(ok=True, result=evaluate(case, locale))
        except MessageError as exc:
            row.update(ok=False, error=str(exc))
        except RecursionError:
            row.update(ok=False, error="DEPTH_LIMIT")
        results.append(row)
    return {"results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit JSON (default)")
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        payload = json.loads(args.fixture.read_text(encoding="utf-8"), parse_float=Decimal,
                             parse_constant=bad_constant)
        report = replay(payload)
    except (OSError, ValueError, DecimalException, RecursionError):
        print('{"error":"INVALID_FIXTURE"}')
        return 1
    output = json.dumps(report, ensure_ascii=False, allow_nan=False)
    print(output.encode("utf-8", "backslashreplace").decode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
