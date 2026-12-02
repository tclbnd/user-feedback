"""Prototype lexical ranker."""
import math
from collections import Counter


class RankError(ValueError):
    """Raised on invalid input payload."""


def int_to_byte4(value):
    return max(0, min(255, int(value)))


def byte4_to_int(byte_val):
    return int(byte_val)


def _round6(val):
    r = round(float(val), 6)
    return 0.0 if r == 0.0 else r


def rank_case(payload, default_name="case"):
    if not isinstance(payload, dict):
        raise RankError("Case payload must be a JSON object")
    name = payload.get("name") or default_name
    query = payload.get("query")
    corpus = payload.get("corpus")
    if not isinstance(query, list) or not query or not isinstance(corpus, list) or not corpus:
        raise RankError("query and corpus must be non-empty lists")

    docs = []
    for item in corpus:
        if "term_freqs" in item and item["term_freqs"] is not None:
            tf = Counter(item["term_freqs"])
        else:
            tf = Counter(item.get("tokens", []))
        length = item.get("length", sum(tf.values()))
        docs.append({"doc_id": item["doc_id"], "tf": tf, "length": int(length)})

    n_docs = len(docs)
    avgdl = sum(d["length"] for d in docs) / float(n_docs)
    bm25_cfg = payload.get("bm25") or {}
    k1 = float(bm25_cfg.get("k1", 1.2))
    b = float(bm25_cfg.get("b", 0.75))

    idf_map = {}
    for term in set(query):
        df = sum(1 for d in docs if d["tf"].get(term, 0) > 0)
        if df > 0:
            ratio = (n_docs - df + 0.5) / (df + 0.5)
            idf_map[term] = math.log(ratio) if ratio > 0 else 0.0
        else:
            idf_map[term] = 0.0

    scored = []
    for d in docs:
        score = 0.0
        for term in query:
            tf = d["tf"].get(term, 0)
            if tf > 0:
                score += float(tf) * idf_map[term] / (1.0 + k1 * (1.0 - b + b * d["length"] / avgdl))
        if score != 0.0:
            scored.append((d["doc_id"], score))

    scored.sort(key=lambda x: (-x[1], x[0]))
    bm25_ranking = [
        {"doc_id": did, "rank": idx, "score": _round6(sc)}
        for idx, (did, sc) in enumerate(scored, 1)
    ]
    rrf_k = float((payload.get("rrf") or {}).get("k", 60))
    rrf_ranking = [
        {"doc_id": item["doc_id"], "rank": idx, "score": _round6(1.0 / (rrf_k + idx))}
        for idx, item in enumerate(bm25_ranking, 1)
    ]
    top_k = int((payload.get("mmr") or {}).get("top_k", len(rrf_ranking) or 1))
    return {
        "name": name,
        "valid": True,
        "error": None,
        "avgdl": _round6(avgdl),
        "docs_meta": [
            {
                "doc_id": d["doc_id"],
                "length": d["length"],
                "norm_byte": int_to_byte4(d["length"]),
                "quantized_length": d["length"],
            }
            for d in docs
        ],
        "bm25_ranking": bm25_ranking,
        "rrf_ranking": rrf_ranking,
        "final_ranking": rrf_ranking[:top_k],
    }
