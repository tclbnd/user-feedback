"""Deterministic k-Shingling + MinHash + LSH + Jaccard deduplication engine.

Implements the contract in README.md:
  * word/char k-Shingling with a short-document fallback;
  * 61-bit Mersenne-prime universal-hash MinHash signatures;
  * band-isolated LSH buckets producing unordered candidate pairs;
  * exact / minhash / none verification against a Jaccard threshold;
  * union-find transitive closure with one representative per cluster.
"""

import hashlib
import re

MERSENNE_PRIME = (1 << 61) - 1

_WORD_TOKEN_RE = re.compile("[0-9a-zA-Z_]+|[\\u4e00-\\u9fff]")
_WHITESPACE_RE = re.compile(r"\s+")


def _word_tokens(text):
    return _WORD_TOKEN_RE.findall(text.lower())


def _shingles(text, mode, k):
    """Return the deduplicated shingle set for ``text``.

    Empty or whitespace-only text yields an empty set.  A document with
    ``0 < n < k`` tokens/characters yields exactly one shingle so it can be
    compared with other documents instead of silently disappearing.
    """
    if mode == "word":
        toks = _word_tokens(text)
        if len(toks) < k:
            return {" ".join(toks)} if toks else set()
        return {" ".join(toks[i : i + k]) for i in range(len(toks) - k + 1)}

    norm = _WHITESPACE_RE.sub(" ", text.strip().lower())
    if len(norm) < k:
        return {norm} if norm else set()
    return {norm[i : i + k] for i in range(len(norm) - k + 1)}


def _base_hash(shingle):
    digest = hashlib.blake2b(shingle.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % MERSENNE_PRIME


def _exact_jaccard(sa, sb):
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _est_jaccard(sa, siga, sb, sigb, num_perm):
    # Empty documents have no shingles; per contract their estimated
    # Jaccard is 0.0 even against another empty document.
    if not sa or not sb or num_perm <= 0:
        return 0.0
    return sum(1 for x, y in zip(siga, sigb) if x == y) / num_perm


def _sig(shingles, num_perm, seed):
    """MinHash signature; empty documents get an all-``P`` signature."""
    if not shingles:
        return [MERSENNE_PRIME] * num_perm
    hashes = [_base_hash(s) for s in shingles]
    out = []
    p = MERSENNE_PRIME
    for i in range(num_perm):
        a = ((i + 1) * 6364136223846793005 + seed * 1442695040888963407) % (p - 1) + 1
        b = ((i + 1) * 2862933555777941757 + seed * 3037000493) % p
        out.append(min((a * x + b) % p for x in hashes))
    return out


class _UnionFind:
    def __init__(self, items):
        self.parent = {x: x for x in items}
        self.rank = {x: 0 for x in items}

    def find(self, x):
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1


class MinHashLSH:
    def __init__(self, documents):
        self.docs = {d["doc_id"]: d["text"] for d in documents}
        self._shingle_cache = {}
        self._sig_cache = {}

    # ---------------------------------------------------------------- helpers
    def _get_shingles(self, doc_id, mode, k):
        key = (doc_id, mode, k)
        if key not in self._shingle_cache:
            self._shingle_cache[key] = _shingles(self.docs[doc_id], mode, k)
        return self._shingle_cache[key]

    def _get_sig(self, doc_id, mode, k, num_perm, seed):
        key = (doc_id, mode, k, num_perm, seed)
        if key not in self._sig_cache:
            self._sig_cache[key] = _sig(self._get_shingles(doc_id, mode, k), num_perm, seed)
        return self._sig_cache[key]

    @staticmethod
    def _pick_representative(members, policy, docs):
        if policy == "longest":
            # max original len(text), ties broken by lexicographically smallest id
            return min(members, key=lambda d: (-len(docs[d]), d))
        return min(members)

    # -------------------------------------------------------------- operations
    def pair_similarity(self, doc_a, doc_b, shingle_mode, shingle_k, num_perm, seed):
        if doc_a not in self.docs or doc_b not in self.docs:
            return {
                "op": "pair_similarity",
                "ok": False,
                "error_code": "UNKNOWN_DOC",
                "exact_jaccard": None,
                "est_jaccard": None,
                "shingle_counts": None,
            }
        sa = self._get_shingles(doc_a, shingle_mode, shingle_k)
        sb = self._get_shingles(doc_b, shingle_mode, shingle_k)
        siga = self._get_sig(doc_a, shingle_mode, shingle_k, num_perm, seed)
        sigb = self._get_sig(doc_b, shingle_mode, shingle_k, num_perm, seed)
        return {
            "op": "pair_similarity",
            "ok": True,
            "error_code": None,
            "exact_jaccard": round(_exact_jaccard(sa, sb), 6),
            "est_jaccard": round(_est_jaccard(sa, siga, sb, sigb, num_perm), 6),
            "shingle_counts": [len(sa), len(sb)],
        }

    def deduplicate(
        self,
        shingle_mode,
        shingle_k,
        num_perm,
        seed,
        bands,
        rows,
        threshold,
        verify_mode,
        keep_policy="first_id",
    ):
        if bands * rows > num_perm:
            return {
                "op": "deduplicate",
                "ok": False,
                "error_code": "INVALID_LSH_CONFIG",
                "kept_ids": None,
                "dropped_ids": None,
                "clusters": None,
                "candidate_pair_count": None,
                "verified_pairs": None,
            }

        sh_map = {
            did: self._get_shingles(did, shingle_mode, shingle_k) for did in self.docs
        }
        sig_map = {
            did: self._get_sig(did, shingle_mode, shingle_k, num_perm, seed)
            for did in self.docs
        }

        # Band-isolated buckets: the key carries the band index so identical
        # slices from different bands never share a bucket.  Empty documents
        # never enter a bucket.
        buckets = {}
        for did, sh in sh_map.items():
            if not sh:
                continue
            sig = sig_map[did]
            for band_idx in range(bands):
                key = (band_idx, tuple(sig[band_idx * rows : (band_idx + 1) * rows]))
                buckets.setdefault(key, set()).add(did)

        candidate_pairs = set()
        for members in buckets.values():
            if len(members) < 2:
                continue
            ordered = sorted(members)
            for i in range(len(ordered)):
                for j in range(i + 1, len(ordered)):
                    candidate_pairs.add((ordered[i], ordered[j]))

        verified = []
        confirmed = []
        for a, b in sorted(candidate_pairs):
            sa, sb = sh_map[a], sh_map[b]
            exact = _exact_jaccard(sa, sb)
            est = _est_jaccard(sa, sig_map[a], sb, sig_map[b], num_perm)
            if verify_mode == "none":
                accept = True
            elif verify_mode == "exact":
                accept = exact >= threshold
            else:  # "minhash"
                accept = est >= threshold
            if accept:
                confirmed.append((a, b))
                verified.append(
                    {
                        "a": a,
                        "b": b,
                        "exact_jaccard": round(exact, 6),
                        "est_jaccard": round(est, 6),
                    }
                )

        uf = _UnionFind(self.docs.keys())
        for a, b in confirmed:
            uf.union(a, b)

        components = {}
        for did in self.docs:
            components.setdefault(uf.find(did), []).append(did)

        clusters = []
        kept_ids = []
        dropped_ids = []
        for members in components.values():
            members = sorted(members)
            rep = self._pick_representative(members, keep_policy, self.docs)
            clusters.append({"representative": rep, "members": members})
            kept_ids.append(rep)
            dropped_ids.extend(m for m in members if m != rep)

        clusters.sort(key=lambda c: c["members"])
        kept_ids.sort()
        dropped_ids.sort()

        return {
            "op": "deduplicate",
            "ok": True,
            "error_code": None,
            "kept_ids": kept_ids,
            "dropped_ids": dropped_ids,
            "clusters": clusters,
            "candidate_pair_count": len(candidate_pairs),
            "verified_pairs": verified,
        }


def run_scenario(documents, operations):
    eng = MinHashLSH(documents)
    out = []
    for item in operations:
        if item["op"] == "pair_similarity":
            out.append(
                eng.pair_similarity(
                    item["doc_a"],
                    item["doc_b"],
                    item["shingle_mode"],
                    item["shingle_k"],
                    item["num_perm"],
                    item["seed"],
                )
            )
        else:
            out.append(
                eng.deduplicate(
                    item["shingle_mode"],
                    item["shingle_k"],
                    item["num_perm"],
                    item["seed"],
                    item["bands"],
                    item["rows"],
                    item["threshold"],
                    item["verify_mode"],
                    item.get("keep_policy", "first_id"),
                )
            )
    return out
