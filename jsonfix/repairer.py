"""Baseline regex-based JSON cleaner (fails on comments/quotes inside strings and truncation)."""

import json
import re


def repair_json(raw):
    s = raw.strip()
    try:
        val = json.loads(s, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
        canon = json.dumps(val, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return {"op": "repair", "ok": True, "error_code": None, "value": val, "canonical_json": canon, "repairs": []}
    except Exception:
        pass

    repairs = set()
    cleaned = s
    if "```" in cleaned:
        m = re.search(r"```[a-zA-Z0-9_-]*\n(.*?)```", cleaned, flags=re.S)
        if m:
            cleaned = m.group(1).strip()
            repairs.add("STRIPPED_FENCE")
    if re.search(r",\s*([}\]])", cleaned):
        cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
        repairs.add("TRAILING_COMMA")
    try:
        val = json.loads(cleaned, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
        canon = json.dumps(val, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return {"op": "repair", "ok": True, "error_code": None, "value": val, "canonical_json": canon, "repairs": sorted(repairs)}
    except Exception:
        return {"op": "repair", "ok": False, "error_code": "UNREPAIRABLE", "value": None, "canonical_json": None, "repairs": sorted(repairs)}


def run_scenario(operations):
    return [repair_json(item["raw"]) for item in operations]
