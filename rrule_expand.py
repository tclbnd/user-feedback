import json
import sys
from pathlib import Path

from rrulesched import expand_schedule


def main(argv):
    if not argv:
        sys.stderr.write("Usage: python3 -B rrule_expand.py <case.json> [more.json ...]\n")
        return 2
    out = []
    for arg in argv:
        p = Path(arg)
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not raw.get("name"):
            raw["name"] = p.stem
        out.append(expand_schedule(raw))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
