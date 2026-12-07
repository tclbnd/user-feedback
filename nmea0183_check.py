import argparse
import json
from pathlib import Path

from nmea0183 import scan


def main():
    parser = argparse.ArgumentParser(description="Read a navigation capture")
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        raw = args.capture.read_bytes()
    except OSError:
        print(json.dumps({"error": "INPUT"}))
        return 1
    print(json.dumps(scan(raw), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
