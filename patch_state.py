"""CLI for applying atomic JSON Patch / JSON Merge Patch transactions to Agent state."""
import json
import sys
from pathlib import Path
from jsonpatchai import evaluate_case


def _err_report(name, message):
    return {
        "name": name,
        "valid": False,
        "error": message,
        "committed_count": 0,
        "rolled_back_count": 0,
        "results": [],
        "final_state": None,
        "final_sha256_prefix": None,
    }


def main(argv):
    if not argv:
        print("Usage: python3 -B patch_state.py <case.json> [case2.json ...]", file=sys.stderr)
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
            rep = _err_report(p.stem, str(exc))
        if not rep.get("valid"):
            has_err = True
        reports.append(rep)
    print(json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if has_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
