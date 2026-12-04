"""Multi-query IR ranking evaluation engine.

Implements Järvelin & Kekäläinen (2002) DCG/NDCG together with the TREC
binary relevance metrics (precision, average precision, reciprocal rank and
recall) over multiple queries, including ranking-quality diagnostics.
"""
import math

# Diagnostic codes reported in the ``diagnostics`` array of each operation.
DUPLICATE_RANKED_DOC = "DUPLICATE_RANKED_DOC"
NO_RELEVANT_DOCS = "NO_RELEVANT_DOCS"
SHORT_RANKING = "SHORT_RANKING"
NEGATIVE_GRADE_CLAMPED = "NEGATIVE_GRADE_CLAMPED"


def _r6(v):
    """Round to 6 decimals and normalize a negative zero / zero to 0.0."""
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def _discount(rank):
    """Position discount ``1 / log2(rank + 1)`` for a 1-based rank."""
    return 1.0 / math.log2(rank + 1)


def _gain(grade, gain_mode):
    """Relevance gain with negative grades clamped to zero.

    Exponential gain follows Järvelin & Kekäläinen 2002: ``2^g - 1``;
    linear gain is simply ``g``.
    """
    g = max(0.0, float(grade))
    if gain_mode == "linear":
        return g
    return math.pow(2.0, g) - 1.0


def _evaluate_query(k, query, gain_mode, rel_threshold):
    qrels = query["qrels"]
    ranking = query["ranking"]
    diagnostics = set()

    if any(grade < 0 for grade in qrels.values()):
        diagnostics.add(NEGATIVE_GRADE_CLAMPED)

    # A duplicate doc keeps its original slot but only its first occurrence
    # contributes gain / binary relevance; later occurrences are ignored.
    # Detection runs over the whole ranking (anti-spam), even beyond k.
    seen_all = set()
    for doc in ranking:
        if doc in seen_all:
            diagnostics.add(DUPLICATE_RANKED_DOC)
            break
        seen_all.add(doc)

    if len(ranking) < k:
        diagnostics.add(SHORT_RANKING)

    # ---- Graded metrics: DCG@k ---------------------------------------
    dcg = 0.0
    seen = set()
    for rank, doc in enumerate(ranking[:k], start=1):
        if doc in seen:
            continue
        seen.add(doc)
        dcg += _gain(qrels.get(doc, 0), gain_mode) * _discount(rank)

    # IDCG@k: ideal order of *all* positively graded qrels documents,
    # descending gain, truncated to k.
    ideal_gains = sorted(
        (_gain(grade, gain_mode) for grade in qrels.values()),
        reverse=True,
    )[:k]
    idcg = sum(g * _discount(rank) for rank, g in enumerate(ideal_gains, start=1))
    ndcg = dcg / idcg if idcg > 0.0 else 0.0

    # ---- Binary relevance metrics (TREC) ------------------------------
    relevant = {doc for doc, grade in qrels.items() if grade >= rel_threshold}
    total_relevant = len(relevant)
    if total_relevant == 0:
        diagnostics.add(NO_RELEVANT_DOCS)

    hits = 0
    precision_sum = 0.0  # sum of P@rank over relevant ranks (for AP@k)
    rr = 0.0
    seen_bin = set()
    for rank, doc in enumerate(ranking[:k], start=1):
        is_hit = False
        if doc not in seen_bin:
            seen_bin.add(doc)
            if doc in relevant:
                is_hit = True
        if is_hit:
            hits += 1
            precision_sum += hits / rank
            if rr == 0.0:
                rr = 1.0 / rank

    # P@k denominator is always k, never the actual (shorter) list length.
    precision = hits / k
    recall = hits / total_relevant if total_relevant > 0 else 0.0
    # AP@k denominator is min(R, k); zero when the query has no relevant docs.
    ap = precision_sum / min(total_relevant, k) if total_relevant > 0 else 0.0

    per_query = {
        "query_id": query["query_id"],
        "dcg": _r6(dcg),
        "idcg": _r6(idcg),
        "ndcg": _r6(ndcg),
        "ap": _r6(ap),
        "rr": _r6(rr),
        "precision": _r6(precision),
        "recall": _r6(recall),
    }
    return per_query, diagnostics


def evaluate_ranking(k, queries, gain_mode="exp", rel_threshold=1):
    per_q = []
    diagnostics = set()
    for query in queries:
        pq, diag = _evaluate_query(k, query, gain_mode, rel_threshold)
        per_q.append(pq)
        diagnostics.update(diag)

    n = len(per_q)
    return {
        "op": "evaluate",
        "k": k,
        "gain_mode": gain_mode,
        "macro": {
            "ndcg": _r6(sum(x["ndcg"] for x in per_q) / n),
            "map": _r6(sum(x["ap"] for x in per_q) / n),
            "mrr": _r6(sum(x["rr"] for x in per_q) / n),
            "precision": _r6(sum(x["precision"] for x in per_q) / n),
            "recall": _r6(sum(x["recall"] for x in per_q) / n),
        },
        "per_query": per_q,
        "diagnostics": sorted(diagnostics),
    }


def run_scenario(operations):
    return [
        evaluate_ranking(
            item["k"], item["queries"],
            gain_mode=item.get("gain_mode", "exp"),
            rel_threshold=item.get("rel_threshold", 1),
        )
        for item in operations
    ]
