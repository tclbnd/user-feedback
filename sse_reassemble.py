#!/usr/bin/env python3
"""CLI for WHATWG SSE parsing, LLM Tool-Call stream reassembly, and usage attribution."""
import json
import sys
from pathlib import Path

from ssetool import evaluate_case


def main(argv):
    if not argv:
        print("Usage: python3 -B sse_reassemble.py <case.json> [more_cases.json ...]", file=sys.stderr)
        return 2
    reports = []
    all_ok = True
    for raw_path in argv:
        p = Path(raw_path)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            reports.append({
                "name": p.stem, "mode": "llm_stream", "valid": False,
                "error": f"read error: {exc}", "sse": None, "events": None,
                "message": None, "usage": None, "attribution": None,
            })
            all_ok = False
            continue
        rep = evaluate_case(data, default_name=p.stem)
        reports.append(rep)
        if not rep["valid"]:
            all_ok = False
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
