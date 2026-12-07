"""Summarize local latency and metric samples."""

import argparse
import json
import math
from pathlib import Path


class InputError(ValueError):
    pass


def number(value, code):
    if type(value) not in (int, float):
        raise InputError(code)
    try:
        value = float(value)
    except OverflowError as error:
        raise InputError(code) from error
    if not math.isfinite(value):
        raise InputError(code)
    return value


def items(fixture, key):
    values = fixture.get(key, [])
    if not isinstance(values, list):
        raise InputError("BAD_FIXTURE")
    return values


def replay(fixture):
    if not isinstance(fixture, dict):
        raise InputError("BAD_FIXTURE")
    alpha = number(fixture.get("alpha", 0.01), "INVALID_ALPHA")
    if not 0 < alpha < 1:
        raise InputError("INVALID_ALPHA")
    samples = sorted(number(value, "INVALID_VALUE") for value in items(fixture, "values"))
    count = len(samples)
    estimates = []
    for request in items(fixture, "quantiles"):
        q = number(request, "INVALID_Q")
        if not 0 <= q <= 1:
            raise InputError("INVALID_Q")
        estimates.append(samples[int(q * (count - 1))] if count else None)
    return {
        "count": count,
        "min": samples[0] if samples else None,
        "max": samples[-1] if samples else None,
        "sum": sum(samples),
        "zero_count": samples.count(0),
        "neg_store": {"range": None, "bins": []},
        "pos_store": {"range": None, "bins": []},
        "quantiles": estimates,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit the JSON report")
    args = parser.parse_args()
    try:
        report = replay(json.loads(args.fixture.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, json.JSONDecodeError):
        report = {"error": {"code": "BAD_FIXTURE"}}
    except InputError as error:
        report = {"error": {"code": str(error)}}
    print(json.dumps(report))
    return int("error" in report)
