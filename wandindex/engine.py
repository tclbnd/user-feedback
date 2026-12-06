"""Sparse document storage and scan-based catalog search."""

class InputError(ValueError):
    pass


def doc_id(raw):
    if type(raw) is not int or raw < 0:
        raise InputError("INVALID_DOC_ID")
    return raw


def positive(raw, code):
    if type(raw) is not int or raw < 1:
        raise InputError(code)
    return raw


def vector(raw):
    if not isinstance(raw, dict):
        raise InputError("INVALID_WEIGHTS")
    return {term: float(weight) for term, weight in raw.items() if weight}


def score_text(value):
    return f"{value:.6f}"


class Index:
    def __init__(self, block_size):
        self.block_size = block_size
        self.documents = {}

    def upsert(self, doc, weights, metadata):
        self.documents[doc] = weights, metadata

    def scan(self, weights, top_k, required):
        ranked = []
        for doc, (candidate, metadata) in self.documents.items():
            if any(metadata.get(key) != expected for key, expected in required.items()):
                continue
            score = sum(weight * candidate.get(term, 0) for term, weight in weights.items())
            if score > 0:
                ranked.append((score, doc))
        ranked.sort(key=lambda hit: (-hit[0], hit[1]))
        return {
            "hits": [{"doc_id": doc, "score": score_text(score)} for score, doc in ranked[:top_k]],
            "scored_docs": len(ranked),
            "blocks_skipped": 0,
        }


def operation(index, raw):
    if not isinstance(raw, dict):
        raise InputError("INVALID_OPERATION")
    op = raw.get("op")
    if op == "upsert":
        doc = doc_id(raw.get("doc_id"))
        weights = vector(raw.get("weights"))
        metadata = raw.get("metadata", {})
        if not isinstance(metadata, dict):
            raise InputError("INVALID_METADATA")
        index.upsert(doc, weights, metadata)
        return {}
    if op == "query":
        top_k = positive(raw.get("top_k"), "INVALID_TOP_K")
        weights = vector(raw.get("weights"))
        required = raw.get("filter", {})
        if not isinstance(required, dict):
            raise InputError("INVALID_FILTER")
        return index.scan(weights, top_k, required)
    raise InputError("INVALID_OPERATION")


def run(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("operations"), list):
        raise InputError("INVALID_FIXTURE")

    index = Index(positive(fixture.get("block_size"), "INVALID_BLOCK_SIZE"))
    results = []
    for raw in fixture["operations"]:
        op = raw.get("op") if isinstance(raw, dict) else None
        try:
            payload = operation(index, raw)
        except InputError as exc:
            payload = {"error": str(exc)}
        except (ValueError, TypeError, OverflowError):
            payload = {"error": "INVALID_WEIGHT"}
        else:
            payload["error"] = None
        results.append({"op": op if isinstance(op, str) else None, **payload})
    return {"results": results, "error": None}
