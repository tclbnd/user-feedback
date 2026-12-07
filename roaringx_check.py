#!/usr/bin/env python3
"""Fixture viewer / CLI entry point for roaringx.

Usage:
    python3 -B roaringx_check.py [--json] fixture.json

Fixture shape (all keys optional except the file itself):
    {
      "left":  [ids...] | {"values": [...], "hex": "...",
                           "ranges": [[lo, hi], ...], "run_optimize": bool},
      "right": <same spec>,
      "op":    "inspect" | "AND" | "OR" | "XOR" | "ANDNOT",
      "rank":  [uint32, ...],
      "select": [int, ...]
    }

Success prints one JSON object and exits 0. Failure prints
``{"error": "CODE"}`` and exits 1; argparse usage errors exit 2.
"""

import argparse
import json
import struct
import sys
from pathlib import Path

from roaringx import (
    OPS,
    RoaringBitmap,
    RoaringError,
    InvalidFixtureError,
    InvalidRangeError,
)


def build_side(spec):
    """Build one operand from a bare id list or a rich side object."""
    if isinstance(spec, list):
        return RoaringBitmap(spec)
    if not isinstance(spec, dict):
        raise InvalidFixtureError("side must be an array or an object")

    hex_stream = spec.get("hex")
    if hex_stream is not None:
        bitmap = RoaringBitmap.from_hex(hex_stream)
    else:
        values = spec.get("values", [])
        if values is None:
            values = []
        bitmap = RoaringBitmap(values)

    for pair in spec.get("ranges", []) or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise InvalidRangeError(
                "each range must be a [lo, hi] pair, got %r" % (pair,))
        lo, hi = pair
        bitmap.range_add(lo, hi)

    if spec.get("run_optimize"):
        bitmap.run_optimize()

    return bitmap


# Compatibility with the original skeleton's helper name.
bitmap = build_side


def render(fixture_path):
    """Load and evaluate a fixture; returns the JSON-serialisable result dict."""
    data = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise InvalidFixtureError("fixture root must be a JSON object")

    result = build_side(data.get("left", []))

    op = data.get("op", "inspect")
    if op is None:
        op = "inspect"
    if op != "inspect":
        if op not in OPS:
            raise InvalidFixtureError("unknown op %r; expected inspect or %s"
                                      % (op, "/".join(OPS)))
        if "right" not in data or data["right"] is None:
            raise InvalidFixtureError("op %s requires a right operand" % op)
        result = result.combine(op, build_side(data["right"]))

    rank_queries = data.get("rank", []) or []
    select_queries = data.get("select", []) or []
    ranks = [result.rank(x) for x in rank_queries]
    selects = [result.select(k) for k in select_queries]

    return {
        "cardinality": len(result),
        "containers": result.summary(),
        "rank": ranks,
        "select": selects,
        "hex": result.serialize().hex(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="roaringx fixture viewer")
    parser.add_argument("fixture", type=Path, help="path to a JSON fixture")
    parser.add_argument("--json", action="store_true",
                        help="accepted for compatibility; output is always JSON")
    args = parser.parse_args(argv)
    try:
        payload = render(args.fixture)
    except RoaringError as exc:
        print(json.dumps({"error": getattr(exc, "code", "INVALID_FIXTURE")}))
        return 1
    except (OSError, ValueError, KeyError, IndexError, TypeError, struct.error):
        # Malformed JSON, missing fixture keys, bad container structures
        # that escaped the typed layer, etc.
        print(json.dumps({"error": "INVALID_FIXTURE"}))
        return 1
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
