"""Preview centroid assignments and retrieval on a vector fixture."""

import argparse
import json
from pathlib import Path
from math import sqrt


def dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def unit(values):
    length = sqrt(dot(values, values))
    return [v / length for v in values]


def signs(vector, centroid):
    data = bytearray((len(vector) + 7) // 8)
    for i, (a, b) in enumerate(zip(vector, centroid)):
        if a >= b:
            data[i // 8] |= 1 << (7 - i % 8)
    return data.hex()


def make_index(rows, centroids, weights):
    postings = [set() for _ in centroids]
    documents = []
    for row in sorted(rows, key=lambda item: item["doc_id"]):
        name = row["doc_id"]
        tokens = []
        for original in row["doc_tokens"]:
            value = unit(original)
            cell = max(range(len(centroids)), key=lambda i: dot(value, centroids[i]))
            tokens.append({"centroid": cell, "residual": signs(value, centroids[cell])})
            postings[cell].add(name)
        documents.append({"doc_id": name, "tokens": tokens, "reconstruction_rmse": 0.0})
    return {
        "bucket_cutoffs": [0.0],
        "bucket_weights": weights,
        "postings": [sorted(keys) for keys in postings],
        "documents": documents,
    }


def search(index, centroids, query):
    tokens = [unit(t) for t in query["q_tokens"]]
    probed = []
    matched = set()
    for token in tokens:
        order = sorted(range(len(centroids)), key=lambda i: -dot(token, centroids[i]))
        cells = order[:query.get("nprobe", 1)]
        probed.append(cells)
        for cell in cells:
            matched.update(index["postings"][cell])

    results = []
    for doc in index["documents"]:
        if doc["doc_id"] not in matched:
            continue
        cells = [t["centroid"] for t in doc["tokens"]]
        score = sum(max(dot(q, centroids[cell]) for cell in cells) for q in tokens)
        results.append({"doc_id": doc["doc_id"], "score": round(score, 6)})
    results.sort(key=lambda row: (-row["score"], row["doc_id"]))
    return {
        "candidate_docs": len(matched),
        "probed_centroids": probed,
        "results": results[:query.get("k", 10)],
    }


def evaluate(payload):
    centroids = payload["centroids"]
    weights = payload.get("bucket_weights", [-0.25, 0.25])
    index = make_index(payload["documents"], centroids, weights)
    result = search(index, centroids, payload["query"])
    return {"index": index, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.fixture.read_text(encoding="utf-8"))
        report = evaluate(data)
    except (OSError, ValueError, KeyError, IndexError, TypeError, ArithmeticError):
        print(json.dumps({"error": "BAD_FIXTURE"}))
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
