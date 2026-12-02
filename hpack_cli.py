"""CLI entrypoint for hpackgw."""
import json
import sys
from pathlib import Path

from hpackgw import decode_session


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        sys.stderr.write("Usage: python3 -B hpack_cli.py <case.json> [case2.json ...]\n")
        return 2
    results = []
    for raw_path in args:
        path = Path(raw_path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{raw_path}: root JSON must be an object")
        payload.setdefault("name", path.stem)
        results.append(decode_session(payload))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
