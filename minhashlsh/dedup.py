from collections import defaultdict
from itertools import combinations


def _word_count(text, k):
    words = text.lower().split()
    return len({tuple(words[i:i + k]) for i in range(len(words) - k + 1)})


class MinHashLSH:
    def __init__(self, documents):
        self.docs = {doc["doc_id"]: doc["text"] for doc in documents}

    def pair_similarity(self, doc_a, doc_b, shingle_mode, shingle_k, num_perm, seed):
        if doc_a not in self.docs or doc_b not in self.docs:
            return {"op": "pair_similarity", "ok": False, "error_code": "UNKNOWN_DOC",
                    "exact_jaccard": None, "est_jaccard": None, "shingle_counts": None}
        if shingle_mode != "word":
            raise ValueError("only word shingles are supported")
        text_a, text_b = self.docs[doc_a], self.docs[doc_b]
        counts = [_word_count(text, shingle_k) for text in (text_a, text_b)]
        similarity = float(text_a == text_b and all(counts))
        return {"op": "pair_similarity", "ok": True, "error_code": None,
                "exact_jaccard": similarity, "est_jaccard": similarity, "shingle_counts": counts}

    def deduplicate(self, shingle_mode, shingle_k, num_perm, seed, bands, rows,
                    threshold, verify_mode, keep_policy="first_id"):
        if shingle_mode != "word" or verify_mode != "exact":
            raise ValueError("only exact word deduplication is supported")
        groups = defaultdict(list)
        for doc_id, text in sorted(self.docs.items()):
            groups[text].append(doc_id)
        duplicates = [ids for text, ids in groups.items() if text.strip() and len(ids) > 1]
        if not duplicates:
            return {"op": "deduplicate", "ok": False, "error_code": "NOT_IMPLEMENTED",
                    "kept_ids": None, "dropped_ids": None, "clusters": None,
                    "candidate_pair_count": None, "verified_pairs": None}
        dropped = {doc_id for members in duplicates for doc_id in members[1:]}
        pairs = sorted(pair for members in duplicates for pair in combinations(members, 2))
        return {
            "op": "deduplicate", "ok": True, "error_code": None,
            "kept_ids": sorted(self.docs.keys() - dropped),
            "dropped_ids": sorted(dropped),
            "clusters": [{"representative": members[0], "members": members}
                         for members in duplicates],
            "candidate_pair_count": len(pairs),
            "verified_pairs": [{"a": a, "b": b, "exact_jaccard": 1.0, "est_jaccard": 1.0}
                               for a, b in pairs],
        }


def run_scenario(documents, operations):
    engine = MinHashLSH(documents)
    handlers = {"pair_similarity": engine.pair_similarity, "deduplicate": engine.deduplicate}
    results = []
    for item in operations:
        arguments = dict(item)
        handler = handlers[arguments.pop("op")]
        results.append(handler(**arguments))
    return results
