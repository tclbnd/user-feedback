"""Baseline IR ranking evaluator with simplified linear DCG and precision."""
import math


def _r6(v):
    x = round(float(v), 6)
    return 0.0 if x == 0.0 else x


def evaluate_ranking(k, queries, gain_mode="exp", rel_threshold=1):
    per_q = []
    for q in queries:
        qrels = q["qrels"]
        ranking = q["ranking"][:k]
        dcg = 0.0
        hits = 0
        for idx, doc in enumerate(ranking, 1):
            rel = qrels.get(doc, 0)
            dcg += rel / math.log2(idx + 1)
            if rel >= rel_threshold:
                hits += 1
        prec = hits / len(ranking) if ranking else 0.0
        per_q.append({
            "query_id": q["query_id"],
            "dcg": _r6(dcg),
            "idcg": _r6(dcg),
            "ndcg": 1.0 if dcg > 0 else 0.0,
            "ap": _r6(prec),
            "rr": 1.0 if hits > 0 else 0.0,
            "precision": _r6(prec),
            "recall": _r6(prec),
        })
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
        "diagnostics": [],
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
