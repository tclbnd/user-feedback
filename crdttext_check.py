import json
import sys
from pathlib import Path

from crdttext import CaseError, evaluate_case


def report(path):
    payload = None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(payload)}
    except (CaseError, KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
        name = payload.get("name") if isinstance(payload, dict) else None
        code = exc.code if isinstance(exc, CaseError) else "BAD_SCHEMA"
        return {"file": path.name, "name": name if isinstance(name, str) and name else path.stem,
                "valid": False, "error": code, "converged": None, "replicas": None}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: crdttext_check.py <case.json> [...]", file=sys.stderr)
        sys.exit(2)
    reports = [report(Path(arg)) for arg in sys.argv[1:]]
    print(json.dumps(reports))
    sys.exit(int(any(not item["valid"] for item in reports)))
