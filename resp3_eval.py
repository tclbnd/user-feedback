"""CLI for evaluating Redis RESP2/RESP3 wire-stream cases."""
import json
import sys
from pathlib import Path
from resp3router import evaluate_case


def main(argv):
    if not argv:
        print("Usage: python3 -B resp3_eval.py <case.json> [case2.json ...]", file=sys.stderr)
        return 2
    reports = []
    has_err = False
    for path_str in argv:
        p = Path(path_str)
        try:
            case = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(case, dict):
                raise ValueError("Case file must be a JSON object")
            case.setdefault("name", p.stem)
            rep = evaluate_case(case)
        except Exception as exc:
            rep = {
                "name": p.stem,
                "valid": False,
                "error": str(exc),
                "frame_count": 0,
                "frames": [],
                "replies": [],
                "pushes": [],
                "inline_commands": [],
            }
        if not rep.get("valid"):
            has_err = True
        reports.append(rep)
    print(json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if has_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
