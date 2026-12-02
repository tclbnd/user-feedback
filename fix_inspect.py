"""CLI entry point for fixrouter."""
import json
import sys
from pathlib import Path

from fixrouter import inspect_session


def main(argv):
    if not argv:
        sys.stderr.write("Usage: python3 -B fix_inspect.py <session.json> [more.json ...]\n")
        return 2
    out = []
    for arg in argv:
        path = Path(arg)
        fallback = path.stem
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
            out.append(inspect_session(spec, fallback_name=fallback))
        except Exception as exc:
            out.append({
                "name": fallback,
                "valid": False,
                "final_expected_seq": 1,
                "disconnected": False,
                "results": [{"id": "session", "valid": False, "action": "reject", "msg_type": None, "seq_num": None, "resend_range": None, "fields": {}, "groups": {}, "error": str(exc)}],
            })
    sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
