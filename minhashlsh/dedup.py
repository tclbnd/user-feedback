import hashlib
import random
from collections import defaultdict
from itertools import combinations

_MERSENNE_PRIME = (1 << 61) - 1
_SHINGLE_MODES = ("word", "char")
_VERIFY_MODES = ("exact", "minhash", "none")
_KEEP_POLICIES = ("first_id", "longest")


def _check_common_params(shingle_mode, shingle_k, num_perm):
    if shingle_mode not in _SHINGLE_MODES:
        raise ValueError("shingle_mode must be 'word' or 'char'")
    if not isinstance(shingle_k, int) or shingle_k <= 0:
        raise ValueError("shingle_k must be a positive integer")
    if not isinstance(num_perm, int) or num_perm <= 0:
        raise ValueError("num_perm must be a positive integer")


def _shingle_set(text, shingle_mode, shingle_k):
    if shingle_mode == "word":
        tokens = text.lower().split()
        return {"\x00".join(tokens[i:i + shingle_k])
                for i in range(len(tokens) - shingle_k + 1)}
    normalized = text.lower()
    return {normalized[i:i + shingle_k]
            for i in range(len(normalized) - shingle_k + 1)}


def _hash_shingle(shingle):
    digest = hashlib.sha1(shingle.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def _exact_jaccard(set_a, set_b):
    # 两个空 shingle 集合视为完全一致（约定为 1.0）。
    union = set_a | set_b
    if not union:
        return 1.0
    return len(set_a & set_b) / len(union)


def _estimated_jaccard(sig_a, sig_b):
    if sig_a is None and sig_b is None:
        return 1.0
    if sig_a is None or sig_b is None:
        return 0.0
    matches = sum(1 for x, y in zip(sig_a, sig_b) if x == y)
    return matches / len(sig_a)


class _MinHash:
    """num_perm 个通用哈希 h(x) = (a*x + b) mod p，系数由 seed 确定。"""

    def __init__(self, num_perm, seed):
        rng = random.Random(seed)
        self._coeffs = [(rng.randrange(1, _MERSENNE_PRIME),
                         rng.randrange(0, _MERSENNE_PRIME))
                        for _ in range(num_perm)]

    def signature(self, shingle_set):
        if not shingle_set:
            return None
        hashes = [_hash_shingle(shingle) for shingle in shingle_set]
        return [min((a * h + b) % _MERSENNE_PRIME for h in hashes)
                for a, b in self._coeffs]


class MinHashLSH:
    def __init__(self, documents):
        self.docs = {doc["doc_id"]: doc["text"] for doc in documents}

    def _signatures(self, shingle_mode, shingle_k, num_perm, seed):
        minhash = _MinHash(num_perm, seed)
        shingle_sets = {}
        signatures = {}
        for doc_id, text in self.docs.items():
            shingles = _shingle_set(text, shingle_mode, shingle_k)
            shingle_sets[doc_id] = shingles
            signatures[doc_id] = minhash.signature(shingles)
        return shingle_sets, signatures

    def pair_similarity(self, doc_a, doc_b, shingle_mode, shingle_k, num_perm, seed):
        _check_common_params(shingle_mode, shingle_k, num_perm)
        if doc_a not in self.docs or doc_b not in self.docs:
            return {"op": "pair_similarity", "ok": False, "error_code": "UNKNOWN_DOC",
                    "exact_jaccard": None, "est_jaccard": None, "shingle_counts": None}
        shingle_sets, signatures = self._signatures(shingle_mode, shingle_k, num_perm, seed)
        exact = _exact_jaccard(shingle_sets[doc_a], shingle_sets[doc_b])
        est = _estimated_jaccard(signatures[doc_a], signatures[doc_b])
        return {"op": "pair_similarity", "ok": True, "error_code": None,
                "exact_jaccard": round(exact, 6), "est_jaccard": round(est, 6),
                "shingle_counts": [len(shingle_sets[doc_a]), len(shingle_sets[doc_b])]}

    def deduplicate(self, shingle_mode, shingle_k, num_perm, seed, bands, rows,
                    threshold, verify_mode, keep_policy="first_id"):
        _check_common_params(shingle_mode, shingle_k, num_perm)
        if keep_policy not in _KEEP_POLICIES:
            raise ValueError("keep_policy must be 'first_id' or 'longest'")
        config_ok = (isinstance(bands, int) and bands > 0
                     and isinstance(rows, int) and rows > 0
                     and bands * rows == num_perm
                     and isinstance(threshold, (int, float))
                     and 0.0 <= threshold <= 1.0
                     and verify_mode in _VERIFY_MODES)
        if not config_ok:
            return {"op": "deduplicate", "ok": False, "error_code": "INVALID_LSH_CONFIG",
                    "kept_ids": None, "dropped_ids": None, "clusters": None,
                    "candidate_pair_count": None, "verified_pairs": None}

        shingle_sets, signatures = self._signatures(shingle_mode, shingle_k, num_perm, seed)
        candidates = self._candidate_pairs(signatures, shingle_sets, bands, rows)
        accepted = self._verify(candidates, shingle_sets, signatures, threshold, verify_mode)
        clusters, dropped = self._cluster(accepted, keep_policy)
        return {
            "op": "deduplicate", "ok": True, "error_code": None,
            "kept_ids": sorted(self.docs.keys() - dropped),
            "dropped_ids": sorted(dropped),
            "clusters": clusters,
            "candidate_pair_count": len(candidates),
            "verified_pairs": [{"a": a, "b": b,
                                "exact_jaccard": round(exact, 6),
                                "est_jaccard": round(est, 6)}
                               for a, b, exact, est in accepted],
        }

    def _candidate_pairs(self, signatures, shingle_sets, bands, rows):
        candidates = set()
        buckets = defaultdict(list)
        for doc_id in sorted(self.docs):
            signature = signatures[doc_id]
            if signature is None:
                continue
            for band in range(bands):
                start = band * rows
                key = (band, tuple(signature[start:start + rows]))
                buckets[key].append(doc_id)
        for ids in buckets.values():
            if len(ids) > 1:
                candidates.update(combinations(ids, 2))
        # 文本非空但 shingle 集合为空（短于 k）的文档无法进入 LSH，
        # 退化为完全相同的原文互为候选，保持“相同文本必被识别”。
        fallback = defaultdict(list)
        for doc_id in sorted(self.docs):
            if not shingle_sets[doc_id] and self.docs[doc_id].strip():
                fallback[self.docs[doc_id]].append(doc_id)
        for ids in fallback.values():
            if len(ids) > 1:
                candidates.update(combinations(ids, 2))
        return sorted(candidates)

    def _verify(self, candidates, shingle_sets, signatures, threshold, verify_mode):
        accepted = []
        for doc_a, doc_b in candidates:
            exact = _exact_jaccard(shingle_sets[doc_a], shingle_sets[doc_b])
            est = _estimated_jaccard(signatures[doc_a], signatures[doc_b])
            if verify_mode == "exact":
                matched = exact >= threshold
            elif verify_mode == "minhash":
                matched = est >= threshold
            else:
                matched = True
            if matched:
                accepted.append((doc_a, doc_b, exact, est))
        return accepted

    def _cluster(self, accepted, keep_policy):
        parent = {doc_id: doc_id for doc_id in self.docs}

        def find(doc_id):
            while parent[doc_id] != doc_id:
                parent[doc_id] = parent[parent[doc_id]]
                doc_id = parent[doc_id]
            return doc_id

        for doc_a, doc_b, *_ in accepted:
            root_a, root_b = find(doc_a), find(doc_b)
            if root_a != root_b:
                parent[max(root_a, root_b)] = min(root_a, root_b)

        groups = defaultdict(list)
        for doc_id in self.docs:
            groups[find(doc_id)].append(doc_id)

        clusters = []
        dropped = set()
        for members in groups.values():
            if len(members) < 2:
                continue
            members.sort()
            if keep_policy == "longest":
                representative = min(members,
                                     key=lambda m: (-len(self.docs[m]), m))
            else:
                representative = members[0]
            clusters.append({"representative": representative, "members": members})
            dropped.update(m for m in members if m != representative)
        clusters.sort(key=lambda cluster: cluster["members"][0])
        return clusters, dropped


def run_scenario(documents, operations):
    engine = MinHashLSH(documents)
    handlers = {"pair_similarity": engine.pair_similarity, "deduplicate": engine.deduplicate}
    results = []
    for item in operations:
        arguments = dict(item)
        handler = handlers[arguments.pop("op")]
        results.append(handler(**arguments))
    return results
