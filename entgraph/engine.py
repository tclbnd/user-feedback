"""Group direct aliases and list immediate relationships."""
import json


class GraphError(ValueError):
    """Invalid input document."""


def load_graph(doc):
    if not isinstance(doc, dict) or not doc.get("name") or not doc.get("entities"):
        raise GraphError("expected a named graph with entities")
    types = {row["entity_id"]: row["type"] for row in doc["entities"]}
    edges = [(row["src"], row["rel"], row["dst"]) for row in doc.get("edges", [])]
    for src, _, dst in edges:
        if src not in types or dst not in types:
            raise GraphError("edge references an unknown entity")
    return types, edges


def redirected_edges(edges, aliases):
    return sorted((aliases.get(src, src), rel, aliases.get(dst, dst)) for src, rel, dst in edges)


def entity_rows(types, attributes, aliases):
    members, fields = {}, {}
    for ident in sorted(types):
        root = aliases.get(ident, ident)
        members.setdefault(root, []).append(ident)
    for record in attributes:
        ident = record["entity_id"]
        root = aliases.get(ident, ident)
        slot = fields.setdefault(root, {})
        key, updated = record["key"], record["updated_at"]
        previous = slot.get(key)
        if previous is None or updated >= previous["updated_at"]:
            slot[key] = {"value": record["value"], "source": ident, "updated_at": updated}
    return [
        {"entity_id": ident, "type": types[ident], "members": members[ident], "attributes": fields.get(ident, {})}
        for ident in sorted(members)
    ]


def query_one(index, op, aliases, edges):
    source = op["from"]
    start = aliases.get(source, source)
    k = op.get("k", 2)
    neighbours = {dst for src, _, dst in redirected_edges(edges, aliases) if src == start}
    nodes = [{"entity_id": ident, "depth": 1} for ident in sorted(neighbours)] if k > 0 else []
    return {"index": index, "start": start, "k": k, "nodes": nodes}


def evaluate_case(doc):
    types, edges = load_graph(doc)
    aliases, merges, queries, errors = {}, [], [], []
    for index, op in enumerate(doc.get("ops", [])):
        if op["op"] == "same_as":
            for left, right in op["pairs"]:
                aliases[right] = left
            merges.append(op["merge_id"])
        elif op["op"] == "query":
            if op["from"] in types:
                queries.append(query_one(index, op, aliases, edges))
            else:
                errors.append({"index": index, "code": "UNKNOWN_ENTITY"})
    return {
        "name": doc["name"],
        "valid": True,
        "error": None,
        "entities": entity_rows(types, doc.get("attributes", []), aliases),
        "edges": [{"src": src, "rel": rel, "dst": dst} for src, rel, dst in redirected_edges(edges, aliases)],
        "stats": {"active_merges": merges, "self_loops_dropped": 0, "duplicate_edges_dropped": 0},
        "queries": queries,
        "op_errors": errors,
    }


def read_report(path):
    doc = None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(doc)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        name = doc.get("name") if isinstance(doc, dict) else None
        report = {"file": path.name, "name": name if isinstance(name, str) else path.stem,
                  "valid": False, "error": str(exc) or type(exc).__name__}
        report.update(dict.fromkeys(("entities", "edges", "stats", "queries", "op_errors")))
        return report
