"""Basic boolean query tokenizer and parser prototype."""
import re
from typing import Any, Dict, List, Optional, Tuple

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*|[\u4e00-\u9fff]")


class QuerySchemaError(ValueError):
    """Raised on malformed case schemas or document definitions."""


class QuerySyntaxError(ValueError):
    """Raised on query-level syntax or constraint errors."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def tokenize_text(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower()) if isinstance(text, str) else []


def tokenize_query(query: str) -> List[Tuple[str, str]]:
    return [("OP" if w in ("AND", "OR", "NOT") else "WORD", w) for w in query.split()]


def _make_leaf(raw: str) -> Dict[str, Any]:
    field, val = (raw.split(":", 1)[0].lower(), raw.split(":", 1)[1]) if ":" in raw else (None, raw)
    if val.startswith("[") and val.endswith("]") and " TO " in val:
        a, b = val[1:-1].split(" TO ", 1)
        return {"kind": "date_range", "field": field, "start": a.strip(), "end": b.strip(), "left_inc": True, "right_inc": True}
    if val.endswith("*"):
        return {"kind": "wildcard", "field": field, "value": val[:-1].lower()}
    if val.startswith('"') and val.endswith('"') and len(val) >= 2:
        return {"kind": "phrase", "field": field, "tokens": tokenize_text(val[1:-1])}
    return {"kind": "term", "field": field, "value": val.lower()}


def _count_terms(node: Dict[str, Any]) -> int:
    k = node["kind"]
    if k in ("and", "or"):
        return _count_terms(node["left"]) + _count_terms(node["right"])
    return _count_terms(node["child"]) if k == "not" else 1


def format_ast(node: Dict[str, Any]) -> str:
    k = node["kind"]
    if k in ("and", "or"):
        return f"({format_ast(node['left'])} {k.upper()} {format_ast(node['right'])})"
    if k == "not":
        return f"(NOT {format_ast(node['child'])})"
    fld = f"{node['field']}:" if node.get("field") else ""
    if k == "date_range":
        return f"{fld}{'[' if node['left_inc'] else '{'}{node['start']} TO {node['end']}{']' if node['right_inc'] else '}'}"
    if k == "wildcard":
        return f"{fld}{node['value']}*"
    if k == "phrase":
        return f'{fld}"{" ".join(node["tokens"])}"'
    return f"{fld}{node['value']}"


def parse_query(query: str, schema: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not isinstance(query, str) or not query.strip():
        raise QuerySyntaxError("empty_query", "query cannot be empty")
    parts = re.findall(r'[A-Za-z0-9_]+:\[[^\]]+\]|"[^"]*"|\(|\)|\S+', query.strip())
    items: List[Any] = []
    i = 0
    while i < len(parts):
        tok = parts[i]
        if tok in ("AND", "OR"):
            items.append(tok)
        elif tok == "NOT" and i + 1 < len(parts):
            items.append({"kind": "not", "child": _make_leaf(parts[i + 1])})
            i += 1
        elif tok.startswith("-") and len(tok) > 1:
            items.append({"kind": "not", "child": _make_leaf(tok[1:])})
        elif tok not in ("(", ")"):
            items.append(_make_leaf(tok))
        i += 1
    if not items or items[0] in ("AND", "OR"):
        raise QuerySyntaxError("invalid_operator", "cannot parse query")
    node, idx = items[0], 1
    while idx < len(items):
        if items[idx] in ("AND", "OR") and idx + 1 < len(items):
            node, idx = {"kind": items[idx].lower(), "left": node, "right": items[idx + 1]}, idx + 2
        else:
            node, idx = {"kind": "and", "left": node, "right": items[idx]}, idx + 1
    return {"ast": node, "canonical": format_ast(node), "depth": 0, "term_count": _count_terms(node), "all_negative": False}
