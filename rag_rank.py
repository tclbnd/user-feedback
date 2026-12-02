#!/usr/bin/env python3
"""CLI entry point for bm25hybrid."""
import json
import sys
from pathlib import Path

from bm25hybrid import RankError, rank_case


def main(argv):
    if not argv:
        sys.stderr.write("Usage: python3 -B rag_rank.py <case.json> [case2.json ...]\n")
        return 2
    results = []
    any_failed = False
    for raw_path in argv:
        path = Path(raw_path)
        fallback = path.stem
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("name"), str) and payload["name"].strip():
                fallback = payload["name"].strip()
            res = rank_case(payload, default_name=fallback)
        except (OSError, ValueError, RankError) as exc:
            res = {
                "name": fallback,
                "valid": False,
                "error": str(exc),
                "avgdl": None,
                "docs_meta": [],
                "bm25_ranking": [],
                "rrf_ranking": [],
                "final_ranking": [],
            }
        if not res["valid"]:
            any_failed = True
        results.append(res)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
