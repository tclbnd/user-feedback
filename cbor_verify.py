"""CLI for RFC 8949 CBOR §4.2 deterministic validation and canonicalization."""
import json
import sys
from pathlib import Path
from cboragent import evaluate_case


def main(argv):
    if not argv:
        print("Usage: python3 -B cbor_verify.py <case.json> [case2.json ...]", file=sys.stderr)
        return 2
    reports, has_err = [], False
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
                "well_formed": False,
                "deterministic": False,
                "error": str(exc),
                "violations": [],
                "input_bytes": 0,
                "canonical_bytes": 0,
                "canonical_hex": None,
                "canonical_sha256": None,
                "summary": None,
            }
        if not (rep.get("well_formed") and rep.get("deterministic")):
            has_err = True
        reports.append(rep)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 1 if has_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
