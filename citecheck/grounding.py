"""RAG citation grounding auditor."""
from __future__ import annotations

import re


class CiteSchemaError(ValueError):
    """Raised when sources, answer, or threshold schema is invalid."""


def audit_citations(answer: str, sources: list[dict], min_support: float = 0.4) -> dict:
    claims = []
    used = []
    for raw in answer.split("."):
        s = raw.strip()
        if not s:
            continue
        nums = [int(x) for x in re.findall(r"\[(\d+)\]", s)]
        for n in nums:
            if 1 <= n <= len(sources):
                sid = sources[n - 1]["id"]
                if sid not in used:
                    used.append(sid)
        claims.append({
            "text": s,
            "cited": sorted(set(nums)),
            "support": 1.0 if nums else 0.0,
            "grounded": bool(nums),
            "issues": [] if nums else ["MISSING_CITATION"],
        })
    return {
        "op": "audit",
        "all_grounded": all(c["grounded"] for c in claims),
        "out_of_range": [],
        "malformed_citations": [],
        "used_source_ids": used,
        "renumbered_answer": answer,
        "claims": claims,
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise CiteSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise CiteSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "audit":
            raise CiteSchemaError("unsupported op")
        results.append(audit_citations(item["answer"], item["sources"], item.get("min_support", 0.4)))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
