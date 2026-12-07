"""Read a replay request and write its report."""

import argparse
import json
import re
from pathlib import Path

from awkmini import render


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    try:
        data = json.loads(args.request.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("request must be an object")
        program, inputs = data.get("program"), data.get("inputs")
        if not isinstance(program, str) or not isinstance(inputs, list):
            raise ValueError("expected program and inputs")
        if any(not isinstance(source, str) for source in inputs):
            raise ValueError("input contents must be strings")
        result = {"output": render(program, inputs)}
    except (OSError, ValueError, IndexError, re.error):
        print('{"error":"request"}')
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
