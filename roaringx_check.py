import argparse
import json
from pathlib import Path
import struct

from roaringx import RoaringBitmap


def bitmap(spec):
    if isinstance(spec, list):
        return RoaringBitmap(spec)
    result = RoaringBitmap(spec.get("values", []))
    for lo, hi in spec.get("ranges", []):
        result.range_add(lo, hi)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = json.loads(args.fixture.read_text(encoding="utf-8"))
        result = bitmap(data.get("left", []))
        op = data.get("op", "inspect")
        if op != "inspect":
            result = result.combine(op, bitmap(data["right"]))
        print(json.dumps({"cardinality": len(result), "containers": result.summary(),
                          "rank": [result.rank(x) for x in data.get("rank", [])],
                          "select": [result.select(k) for k in data.get("select", [])],
                          "hex": result.serialize().hex()}))
    except (OSError, ValueError, KeyError, IndexError, TypeError, struct.error):
        print(json.dumps({"error": "INVALID_FIXTURE"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
