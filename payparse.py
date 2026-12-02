"""CLI entrypoint for iso8583pay."""
import json
import sys
from pathlib import Path

from iso8583pay import parse_message


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        sys.stderr.write("Usage: python3 -B payparse.py <case.json> [case2.json ...]\n")
        return 2
    out = []
    for raw_path in args:
        path = Path(raw_path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{raw_path}: root JSON must be an object")
        payload.setdefault("name", path.stem)
        out.append(parse_message(payload))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
