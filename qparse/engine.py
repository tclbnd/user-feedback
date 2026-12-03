"""In-memory document evaluation for qparse ASTs and case runner."""
from typing import Any, Dict, List, Optional

from .parser import (
    QuerySchemaError,
    QuerySyntaxError,
    parse_iso_date,
    parse_query,
    resolve_schema,
    tokenize_text,
)


def _field_values(doc: Dict[str, Any], field: str) -> List[str]:
    """Return all string values of ``field`` in a document.

    List fields yield each string element independently (phrases never span
    list items).  Document keys are matched case-insensitively as a lenient
    fallback while the canonical schema field names are lowercase.
    """
    value = doc.get(field)
    if value is None:
        lowered = field.lower()
        for key, candidate in doc.items():
            if isinstance(key, str) and key.lower() == lowered:
                value = candidate
                break
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _phrase_matches(values: List[str], phrase_tokens: List[str]) -> bool:
    """Contiguous token-sequence equality inside one field/list element."""
    width = len(phrase_tokens)
    if width == 0:
        return False
    for value in values:
        tokens = tokenize_text(value)
        if len(tokens) < width:
            continue
        for start in range(len(tokens) - width + 1):
            if tokens[start:start + width] == phrase_tokens:
                return True
    return False


def _date_hit(value: str, node: Dict[str, Any]) -> bool:
    day = parse_iso_date(value)
    if day is None:
        return False
    if node["kind"] == "date":
        target = parse_iso_date(node["value"])
        return target is not None and day == target

    if node["start"] != "*":
        start = parse_iso_date(node["start"])
        if start is None:
            return False
        if node["left_inc"]:
            if day < start:
                return False
        elif day <= start:
            return False
    if node["end"] != "*":
        end = parse_iso_date(node["end"])
        if end is None:
            return False
        if node["right_inc"]:
            if day > end:
                return False
        elif day >= end:
            return False
    return True


def _match(node: Dict[str, Any], doc: Dict[str, Any], defaults: List[str]) -> bool:
    kind = node["kind"]
    if kind == "and":
        return _match(node["left"], doc, defaults) and _match(node["right"], doc, defaults)
    if kind == "or":
        return _match(node["left"], doc, defaults) or _match(node["right"], doc, defaults)
    if kind == "not":
        return not _match(node["child"], doc, defaults)

    fields = [node["field"]] if node.get("field") else defaults

    if kind in ("date_range", "date"):
        return any(_date_hit(value, node)
                   for field in fields
                   for value in _field_values(doc, field))

    if kind == "phrase":
        return any(_phrase_matches(_field_values(doc, field), node["tokens"])
                   for field in fields)

    if kind == "wildcard":
        stem = node["value"]
        return any(
            any(token.startswith(stem) for token in tokenize_text(value))
            for field in fields
            for value in _field_values(doc, field)
        )

    # Exact word equality against the document's token stream.
    return any(
        node["value"] in tokenize_text(value)
        for field in fields
        for value in _field_values(doc, field)
    )


def evaluate_query(query: str,
                   documents: Optional[List[Dict[str, Any]]] = None,
                   schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Parse, validate and evaluate ``query``; return the search result row."""
    parsed = parse_query(query, schema)
    defaults = parsed["schema"]["default_fields"]
    docs = documents if isinstance(documents, list) else []

    matched_ids: List[Any] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        if _match(parsed["ast"], doc, defaults):
            matched_ids.append(doc.get("id"))

    return {
        "ok": True,
        "error_code": None,
        "error": None,
        "canonical": parsed["canonical"],
        "depth": parsed["depth"],
        "term_count": parsed["term_count"],
        "all_negative": parsed["all_negative"],
        "matched_ids": matched_ids,
        "match_count": len(matched_ids),
    }


def _validate_documents(documents: Any, date_fields: List[str]) -> List[Dict[str, Any]]:
    if documents is None:
        return []
    if not isinstance(documents, list):
        raise QuerySchemaError("case field 'documents' must be a list of document objects")
    seen_ids = set()
    for index, doc in enumerate(documents):
        if not isinstance(doc, dict):
            raise QuerySchemaError(f"documents[{index}] must be a JSON object")
        doc_id = doc.get("id")
        if not isinstance(doc_id, str) or not doc_id:
            raise QuerySchemaError(
                f"documents[{index}] must have a unique non-empty string 'id'")
        if doc_id in seen_ids:
            raise QuerySchemaError(f"duplicate document id: {doc_id!r}")
        seen_ids.add(doc_id)
        for key, value in doc.items():
            if key == "id":
                continue
            if isinstance(value, str):
                continue
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                continue
            raise QuerySchemaError(
                f"document {doc_id!r} field {key!r} must be a string or a list of strings")
        for field in date_fields:
            if field in doc:
                date_value = doc[field]
                if not isinstance(date_value, str) or parse_iso_date(date_value) is None:
                    raise QuerySchemaError(
                        f"document {doc_id!r} date field {field!r} must be a valid "
                        f"YYYY-MM-DD string, got {date_value!r}")
    return documents


def _error_row(op: Any, exc: QuerySyntaxError, with_matches: bool) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "op": op if isinstance(op, str) else None,
        "ok": False,
        "error_code": exc.code,
        "error": exc.message,
        "canonical": None,
        "depth": None,
        "term_count": None,
        "all_negative": None,
    }
    if with_matches:
        row["matched_ids"] = []
        row["match_count"] = 0
    return row


def evaluate_case(case: Any, default_name: str = "case") -> Dict[str, Any]:
    """Validate a case object and run all of its operations.

    Case/schema/document problems produce ``{"valid": false, ...}``; query
    problems are reported per operation with ``ok: false`` and an error code
    while the case itself remains ``valid: true``.
    """
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) \
        else default_name
    try:
        if not isinstance(case, dict):
            raise QuerySchemaError("case must be a JSON object")
        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise QuerySchemaError(
                "case must contain a non-empty 'operations' list")

        base_schema = case.get("schema")
        if base_schema is not None and not isinstance(base_schema, dict):
            raise QuerySchemaError("case 'schema' must be a JSON object")

        # Resolve/validate the case-level schema once (also drives document
        # date validation) before touching any operation.
        base_resolved = resolve_schema(base_schema)
        documents = _validate_documents(case.get("documents"),
                                        base_resolved["date_fields"])

        results: List[Dict[str, Any]] = []
        for op in operations:
            if not isinstance(op, dict):
                raise QuerySchemaError("each operation must be a JSON object")
            kind = op.get("op")
            if kind not in ("parse", "search"):
                raise QuerySchemaError(f"unknown op: {kind!r} (expected 'parse' or 'search')")
            query = op.get("query")
            if not isinstance(query, str):
                raise QuerySchemaError(f"operation {kind!r} requires a string 'query'")
            op_schema = op.get("schema")
            if op_schema is not None and not isinstance(op_schema, dict):
                raise QuerySchemaError("operation 'schema' must be a JSON object")
            merged_schema = {**(base_schema or {}), **(op_schema or {})}

            try:
                if kind == "parse":
                    parsed = parse_query(query, merged_schema)
                    results.append({
                        "op": "parse",
                        "ok": True,
                        "error_code": None,
                        "error": None,
                        "canonical": parsed["canonical"],
                        "depth": parsed["depth"],
                        "term_count": parsed["term_count"],
                        "all_negative": parsed["all_negative"],
                    })
                else:
                    results.append({"op": "search",
                                   **evaluate_query(query, documents, merged_schema)})
            except QuerySchemaError:
                # A bad per-operation schema is a case-level schema error.
                raise
            except QuerySyntaxError as exc:
                results.append(_error_row(kind, exc, with_matches=(kind == "search")))
            except Exception as exc:  # defensive: never crash the whole batch
                results.append(_error_row(
                    kind, QuerySyntaxError("internal_error", f"unexpected parser failure: {exc}"),
                    with_matches=(kind == "search")))

        return {"name": name, "valid": True, "error": None, "results": results}
    except QuerySchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
