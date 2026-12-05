"""Baseline MinHash LSH deduplicator with naive bucket keys and greedy drop."""

import hashlib
import re

MERSENNE_PRIME = (1 << 61) - 1


def _shingles(text, mode, k):
    if mode == "word":
        toks = re.findall(r"[0-9a-zA-Z_]+", text.lower())
        return {" ".join(toks[i : i + k]) for i in range(max(0, len(toks) - k + 1))}
    norm = re.sub(r"\s+", " ", text.strip().lower())
    return {norm[i : i + k] for i in range(max(0, len(norm) - k + 1))}


def _sig(shingles, num_perm, seed):
    if not shingles:
        return [MERSENNE_PRIME] * num_perm
    hashes = [int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big") % MERSENNE_PRIME for s in shingles]
    out = []
    for i in range(num_perm):
        a = ((i + 1) * 6364136223846793005 + seed * 1442695040888963407) % (MERSENNE_PRIME - 1) + 1
        b = ((i + 1) * 2862933555777941757 + seed * 3037000493) % MERSENNE_PRIME
        out.append(min((a * x + b) % MERSENNE_PRIME for x in hashes))
    return out


class MinHashLSH:
    def __init__(self, documents):
        self.docs = {d["doc_id"]: d["text"] for d in documents}

    def pair_similarity(self, doc_a, doc_b, shingle_mode, shingle_k, num_perm, seed):
        if doc_a not in self.docs or doc_b not in self.docs:
            return {"op": "pair_similarity", "ok": False, "error_code": "UNKNOWN_DOC", "exact_jaccard": None, "est_jaccard": None, "shingle_counts": None}
        sa = _shingles(self.docs[doc_a], shingle_mode, shingle_k)
        sb = _shingles(self.docs[doc_b], shingle_mode, shingle_k)
        siga = _sig(sa, num_perm, seed)
        sigb = _sig(sb, num_perm, seed)
        exact = len(sa & sb) / len(sa | sb) if (sa or sb) else 0.0
        est = sum(1 for x, y in zip(siga, sigb) if x == y) / num_perm if (sa and sb) else 0.0
        return {"op": "pair_similarity", "ok": True, "error_code": None, "exact_jaccard": round(exact, 6), "est_jaccard": round(est, 6), "shingle_counts": [len(sa), len(sb)]}

    def deduplicate(self, shingle_mode, shingle_k, num_perm, seed, bands, rows, threshold, verify_mode, keep_policy="first_id"):
        sh_map = {did: _shingles(txt, shingle_mode, shingle_k) for did, txt in self.docs.items()}
        sig_map = {did: _sig(sh_map[did], num_perm, seed) for did in self.docs}
        buckets = {}
        for did, sig in sig_map.items():
            for b in range(bands):
                key = tuple(sig[b * rows : (b + 1) * rows])
                buckets.setdefault(key, []).append(did)
        cands = set()
        for members in buckets.values():
            ms = sorted(members)
            for i in range(len(ms)):
                for j in range(i + 1, len(ms)):
                    cands.add((ms[i], ms[j]))
        verified = []
        dropped = set()
        for a, b in sorted(cands):
            sa, sb = sh_map[a], sh_map[b]
            exact = len(sa & sb) / len(sa | sb) if (sa or sb) else 0.0
            est = sum(1 for x, y in zip(sig_map[a], sig_map[b]) if x == y) / num_perm
            verified.append({"a": a, "b": b, "exact_jaccard": round(exact, 6), "est_jaccard": round(est, 6)})
            dropped.add(b)
        kept = sorted(d for d in self.docs if d not in dropped)
        return {
            "op": "deduplicate",
            "ok": True,
            "error_code": None,
            "kept_ids": kept,
            "dropped_ids": sorted(dropped),
            "clusters": [],
            "candidate_pair_count": len(cands),
            "verified_pairs": verified,
        }


def run_scenario(documents, operations):
    eng = MinHashLSH(documents)
    out = []
    for item in operations:
        if item["op"] == "pair_similarity":
            out.append(eng.pair_similarity(item["doc_a"], item["doc_b"], item["shingle_mode"], item["shingle_k"], item["num_perm"], item["seed"]))
        else:
            out.append(eng.deduplicate(item["shingle_mode"], item["shingle_k"], item["num_perm"], item["seed"], item["bands"], item["rows"], item["threshold"], item["verify_mode"], item.get("keep_policy", "first_id")))
    return out
