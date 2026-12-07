import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from gpxtrack import summarize


def main():
    parser = argparse.ArgumentParser(description="Summarize GPX track segments")
    parser.add_argument("input", type=Path)
    parser.add_argument("--max-speed", type=float, default=30.0)
    parser.add_argument("--elevation-threshold", type=float, default=3.0)
    parser.add_argument("--tolerance", type=float, default=15.0)
    args = parser.parse_args()
    try:
        report = summarize(args.input.read_bytes(), args.max_speed,
                           args.elevation_threshold, args.tolerance)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    except (OSError, ET.ParseError, ValueError, OverflowError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
