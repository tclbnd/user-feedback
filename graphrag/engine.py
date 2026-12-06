"""One-hop graph evidence for a query."""
import json


class CaseError(ValueError):
    """Invalid input document."""


def index_graph(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    texts = {row["id"]: row["text"] for row in doc["entities"]}
    neighbours = {ident: [] for ident in texts}
    for edge in doc["relations"]:
        source, target = edge["source"], edge["target"]
        if source not in texts or target not in texts:
            raise CaseError("relation references an unknown entity")
        neighbours[source].append((target, edge["weight"]))
        neighbours[target].append((source, edge["weight"]))
    return texts, neighbours


def expand(seeds, neighbours):
    found = {seed: (1.0, 0) for seed in seeds}
    for seed in seeds:
        if seed not in neighbours:
            raise CaseError("query references an unknown seed")
        for ident, weight in neighbours[seed]:
            if ident not in seeds and weight > found.get(ident, (0, 0))[0]:
                found[ident] = (weight, 1)
    return [
        {"id": ident, "hops": hops, "score": score}
        for ident, (score, hops) in sorted(found.items(), key=lambda item: (-item[1][0], item[1][1], item[0]))
    ]


def pack_entities(entities, texts, budget):
    context = []
    skipped = []
    used = 0
    for entity in entities:
        ident = entity["id"]
        text = texts[ident]
        cost = len(text)
        if used + cost > budget:
            skipped.append(f"entity:{ident}")
            continue
        context.append({
            "kind": "entity",
            "id": ident,
            "priority": entity["score"],
            "tokens": cost,
            "truncated": False,
            "text": text,
        })
        used += cost
    return context, used, skipped


def run_query(query, texts, neighbours):
    entities = expand(query["seeds"], neighbours)
    context, used, skipped = pack_entities(entities, texts, query["budget"])
    return {
        "id": query["id"],
        "entities": entities,
        "context": context,
        "used_tokens": used,
        "skipped": skipped,
    }


def evaluate_case(doc):
    texts, neighbours = index_graph(doc)
    results = [run_query(query, texts, neighbours) for query in doc["queries"]]
    return {"name": doc["name"], "valid": True, "error": None, "queries": results}


def read_report(path):
    doc = None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(doc)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        name = doc.get("name") if isinstance(doc, dict) else None
        return {
            "file": path.name,
            "name": name if isinstance(name, str) else path.stem,
            "valid": False,
            "error": str(exc) or type(exc).__name__,
            "queries": None,
        }
