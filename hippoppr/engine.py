"""Knowledge-graph Personalized PageRank prototype for passage retrieval."""
import json

DEFAULTS = {"damping": 0.5, "tol": 1e-9, "max_iter": 100, "top_k": 5, "passage_weight_factor": 0.05,
            "synonym_threshold": 0.8, "directed": False, "exclude_docs": []}


class FixtureError(Exception):
    code = property(lambda self: self.args[0])


def build(data, opts):
    adj = {node: {} for node in list(data["entities"]) + list(data["passages"])}
    for row in data.get("triples", []):
        src, dst, weight = row[0], row[2], row[3] if len(row) > 3 else 1.0
        if src not in adj or dst not in adj:
            raise FixtureError("UNKNOWN_NODE")
        adj[src][dst] = weight
        if not opts["directed"]:
            adj[dst][src] = weight
    for left, right, score in data.get("synonyms", []):
        if score > opts["synonym_threshold"]:
            adj[left][right] = adj[right][left] = score
    for doc, mentions in data["passages"].items():
        for entity, count in mentions.items():
            adj[entity][doc] = adj[doc][entity] = count
    return adj


def retrieve(data):
    if any(key not in data for key in ("name", "entities", "passages", "query")):
        raise FixtureError("INVALID_FIXTURE")
    opts = dict(DEFAULTS, **data.get("options", {}))
    adj, damping = build(data, opts), opts["damping"]
    raw = dict(data["query"]["seeds"])
    for doc, weight in data["query"].get("priors", {}).items():
        raw[doc] = raw.get(doc, 0) + opts["passage_weight_factor"] * weight
    vector = {key: value / sum(raw.values()) for key, value in raw.items()}
    out = {node: sum(row.values()) for node, row in adj.items()}
    rank = {node: vector.get(node, 0.0) for node in adj}
    for step in range(1, opts["max_iter"] + 1):
        leaked = sum(rank[node] for node in adj if not adj[node])
        nxt = {node: (1 - damping) * vector.get(node, 0.0) + damping * leaked / len(adj) for node in adj}
        for node, row in adj.items():
            for dst, weight in row.items():
                nxt[dst] += damping * rank[node] * weight / out[node]
        residual, rank = sum(abs(nxt[node] - rank[node]) for node in adj), nxt
        if residual < opts["tol"]:
            break
    docs = sorted((d for d in data["passages"] if d not in opts["exclude_docs"]), key=lambda d: -rank[d])
    return {"name": data["name"], "error": None, "nodes": len(adj), "edges": sum(map(len, adj.values())),
            "dangling": sorted(node for node in adj if not adj[node]), "converged": residual < opts["tol"],
            "iterations": step, "seeds": [{"id": k, "weight": round(v, 6)} for k, v in sorted(vector.items(), key=lambda i: -i[1])],
            "results": [{"rank": i + 1, "doc_id": d, "score": round(rank[d], 6)} for i, d in enumerate(docs[:opts["top_k"]])]}


def run_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return retrieve(json.load(handle))
    except (OSError, ValueError):
        return {"error": "INVALID_FIXTURE"}
    except FixtureError as exc:
        return {"error": exc.code}
