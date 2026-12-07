"""Evaluate introductory single-pattern SELECT requests."""

import re


class QueryError(ValueError):
    pass


VARIABLE = r"\?([A-Za-z_]\w*)"
SIMPLE = re.compile(
    rf"\s*SELECT\s+((?:\?[\w]+\s*)+)\s+WHERE\s*\{{\s*"
    rf"{VARIABLE}\s+(<[^>]+>|{VARIABLE})\s+{VARIABLE}\s*\.?\s*\}}\s*",
    re.IGNORECASE,
)


def parse(query):
    match = SIMPLE.fullmatch(query)
    if not match:
        raise QueryError("SYNTAX")
    projection, subject, predicate, predicate_var, obj = match.groups()
    slots = [subject, predicate_var, obj]
    constant = {"type": "uri", "value": predicate[1:-1]} if predicate_var is None else None
    return re.findall(VARIABLE, projection), slots, constant


def check_triple(triple):
    if not isinstance(triple, list) or len(triple) != 3:
        raise QueryError("BAD_FIXTURE")
    for term in triple:
        if not isinstance(term, dict) or term.get("type") not in ("uri", "bnode", "literal"):
            raise QueryError("BAD_FIXTURE")
        if not isinstance(term.get("value"), str):
            raise QueryError("BAD_FIXTURE")


def match_triple(triple, names, predicate):
    if predicate is not None and triple[1] != predicate:
        return None
    row = {}
    for name, term in zip(names, triple):
        if name is None:
            continue
        if name in row and row[name] != term:
            return None
        row[name] = term
    return row


def evaluate(fixture):
    if not isinstance(fixture, dict):
        raise QueryError("BAD_FIXTURE")
    triples = fixture.get("triples")
    query = fixture.get("query")
    if not isinstance(query, str) or not isinstance(triples, list):
        raise QueryError("BAD_FIXTURE")
    columns, slots, predicate = parse(query)
    rows = []
    for triple in triples:
        check_triple(triple)
        row = match_triple(triple, slots, predicate)
        if row is not None:
            rows.append({name: row[name] for name in columns if name in row})
    return {"head": {"vars": columns}, "results": {"bindings": rows}}
