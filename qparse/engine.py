"""Basic in-memory document evaluation prototype."""
from typing import Any, Dict, List, Optional
from .parser import QuerySchemaError, QuerySyntaxError, parse_query, tokenize_text


def _vals(doc: Dict[str, Any], field: str) -> List[str]:
    v = doc.get(field)
    return [v] if isinstance(v, str) else ([x for x in v if isinstance(x, str)] if isinstance(v, list) else [])


def _match(node: Dict[str, Any], doc: Dict[str, Any], defaults: List[str]) -> bool:
    k = node["kind"]
    if k == "and":
        return _match(node["left"], doc, defaults) and _match(node["right"], doc, defaults)
    if k == "or":
        return _match(node["left"], doc, defaults) or _match(node["right"], doc, defaults)
    if k == "not":
        return not _match(node["child"], doc, defaults)
    fields = [node["field"]] if node.get("field") else defaults
    if k == "date_range":
        return any((node["start"] == "*" or v >= node["start"]) and (node["end"] == "*" or v <= node["end"])
                   for f in fields for v in _vals(doc, f))
    if k == "phrase":
        needle = " ".join(node["tokens"])
        return any(needle in v.lower() for f in fields for v in _vals(doc, f))
    if k == "wildcard":
        return any(t.startswith(node["value"]) for f in fields for v in _vals(doc, f) for t in tokenize_text(v))
    return any(node["value"] in tokenize_text(v) for f in fields for v in _vals(doc, f))


def evaluate_query(query: str, documents: List[Dict[str, Any]], schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    parsed = parse_query(query, schema)
    defaults = (schema or {}).get("default_fields") or ["title", "body"]
    matched = [d["id"] for d in documents if _match(parsed["ast"], d, defaults)]
    return {"ok": True, "error_code": None, "error": None, "canonical": parsed["canonical"],
            "depth": parsed["depth"], "term_count": parsed["term_count"], "all_negative": parsed["all_negative"],
            "matched_ids": matched, "match_count": len(matched)}


def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise QuerySchemaError("case must be an object with a non-empty operations list")
        docs, base_schema, results = case.get("documents", []), case.get("schema") or {}, []
        for op in case["operations"]:
            kind, merged = op.get("op"), {**base_schema, **(op.get("schema") or {})}
            try:
                if kind == "parse":
                    p = parse_query(op.get("query"), merged)
                    results.append({"op": "parse", "ok": True, "error_code": None, "error": None,
                                    "canonical": p["canonical"], "depth": p["depth"],
                                    "term_count": p["term_count"], "all_negative": p["all_negative"]})
                elif kind == "search":
                    results.append({"op": "search", **evaluate_query(op.get("query"), docs, merged)})
                else:
                    raise QuerySchemaError(f"unsupported op: {kind!r}")
            except QuerySyntaxError as exc:
                row = {"op": kind, "ok": False, "error_code": exc.code, "error": exc.message,
                       "canonical": None, "depth": None, "term_count": None, "all_negative": None}
                if kind == "search":
                    row.update({"matched_ids": [], "match_count": 0})
                results.append(row)
        return {"name": name, "valid": True, "error": None, "results": results}
    except QuerySchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
