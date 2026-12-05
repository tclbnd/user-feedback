"""IMAP sequence-set and SEARCH evaluator."""
from __future__ import annotations


class ImapSetError(ValueError):
    """Raised on invalid IMAP sequence-set, SEARCH syntax, or message schema."""


def parse_sequence_set(expr: str) -> list[list]:
    if not isinstance(expr, str) or not expr:
        raise ImapSetError("empty sequence_set")
    out = []
    for part in expr.split(","):
        if ":" in part:
            a, b = part.split(":", 1)
            out.append([a if a == "*" else int(a), b if b == "*" else int(b)])
        else:
            v = part if part == "*" else int(part)
            out.append([v, v])
    return out


def expand_sequence_set(expr: str, messages: list[dict], uid_mode: bool = False) -> list[int]:
    ranges = parse_sequence_set(expr)
    if not messages:
        return []
    n = len(messages)
    hits = set()
    for a, b in ranges:
        lo = n if a == "*" else a
        hi = n if b == "*" else b
        for idx, m in enumerate(messages, 1):
            val = m["uid"] if uid_mode else idx
            if lo <= val <= hi:
                hits.add(val)
    return sorted(hits)


def parse_search_query(query: str) -> dict:
    toks = query.split()
    return {"type": "raw", "tokens": toks}


def evaluate_search(query: str, messages: list[dict], uid_mode: bool = False) -> list[int]:
    toks = query.strip().split()
    out = []
    for idx, m in enumerate(messages, 1):
        flags = {f.lower() for f in m.get("flags", [])}
        ok = True
        for t in toks:
            up = t.upper()
            if up == "SEEN" and "\\seen" not in flags:
                ok = False
            elif up == "UNSEEN" and "\\seen" in flags:
                ok = False
        if ok:
            out.append(m["uid"] if uid_mode else idx)
    return out


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise ImapSetError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise ImapSetError("operations must be non-empty list")
    results = []
    for item in ops:
        op = item.get("op")
        if op == "parse_set":
            results.append({"op": "parse_set", "ranges": parse_sequence_set(item["sequence_set"])})
        elif op == "expand":
            results.append({"op": "expand", "matched": expand_sequence_set(item["sequence_set"], item["messages"], item.get("uid_mode", False))})
        elif op == "search":
            results.append({"op": "search", "matched": evaluate_search(item["query"], item["messages"], item.get("uid_mode", False))})
        else:
            raise ImapSetError(f"unsupported op: {op}")
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
