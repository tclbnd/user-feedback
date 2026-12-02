"""Hybrid lexical/vector ranker.

Pipeline:

1. Parse and validate a case payload (query, corpus, BM25 config, optional
   extra retrieval routes, RRF config and MMR config).
2. Score every positive BM25 hit with Apache Lucene's ``BM25Similarity``
   formula, using Lucene-style ``log(1 + (N-df+0.5)/(df+0.5))`` IDF and the
   ``SmallFloat`` 8-bit quantized document length in the length norm.
   ``avgdl`` is always derived from the raw ``length`` values.
3. Fuse the positive BM25 route with every ``extra_rankings`` route using
   weighted Reciprocal Rank Fusion (RRF).  Output ranks use 1-based
   competition ranking (``1, 2, 2, 4`` on ties).
4. Either truncate the fused list (MMR disabled) or run greedy Maximal
   Marginal Relevance selection with min-max normalized RRF relevance and
   zero-vector-safe cosine similarity.

The module is dependency-free and targets Python 3.9.
"""
import math
from collections import Counter

__all__ = ["RankError", "int_to_byte4", "byte4_to_int", "rank_case"]


class RankError(ValueError):
    """Raised on invalid input payload."""


# ---------------------------------------------------------------------------
# Lucene SmallFloat-style 8-bit length-norm quantization
# ---------------------------------------------------------------------------
# The norm byte uses the same idea as Lucene's ``SmallFloat`` packed floats:
# an exponent nibble plus a mantissa nibble with an implicit leading 1.
# Here the codec is applied to integer document lengths.  Encoding truncates
# the significand toward zero (as ``SmallFloat.floatToByte`` does) so that
# e.g. lengths 40 and 41 collapse to the same quantized length 40.
_MANT_BITS = 4
_EXP_BITS = 8 - _MANT_BITS
_MANT_MASK = (1 << _MANT_BITS) - 1
_EXP_MASK = (1 << _EXP_BITS) - 1
_BYTE_MAX = 0xFF
_INT32_MAX = 2147483647


def int_to_byte4(value):
    """Quantize a non-negative integer length into an 8-bit norm byte.

    Byte layout::

        bits 7..4 : exponent (floor(log2(length)); 0 marks the exact
                    small-integer region 0..15)
        bits 3..0 : the 4 stored mantissa bits (after the implicit leading 1)

    Small lengths (``0..15``) are encoded identity so that the norm byte and
    the original length coincide.  Larger lengths are truncated to a 5
    significant-bit grid and packed.  Values beyond the representable range
    saturate at ``255``.
    """
    if isinstance(value, bool):
        raise RankError("byte4 value must be an integer")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise RankError("byte4 value must be an integer") from exc
    if n < 0:
        n = 0
    if n > _INT32_MAX:
        n = _INT32_MAX
    if n == 0:
        return 0
    exp = n.bit_length() - 1
    if exp < _MANT_BITS:
        # Exact region: the byte value itself is the integer (0..15).
        return n & _BYTE_MAX
    if exp > _EXP_MASK:
        # Exponent field overflow: saturate at the largest representable byte.
        return _BYTE_MAX
    mant = (n >> (exp - _MANT_BITS)) & _MANT_MASK
    return ((exp & _EXP_MASK) << _MANT_BITS) | mant


def byte4_to_int(byte_val):
    """Decode a norm byte produced by :func:`int_to_byte4` into a length."""
    if isinstance(byte_val, bool):
        raise RankError("norm byte must be an integer")
    try:
        b = int(byte_val) & _BYTE_MAX
    except (TypeError, ValueError) as exc:
        raise RankError("norm byte must be an integer") from exc
    exp = b >> _MANT_BITS
    mant = b & _MANT_MASK
    if exp == 0:
        # Exact small-integer region.
        return mant
    # Reconstruct the truncated significand: (1 + mant / 2^M) * 2^exp.
    numerator = (1 << _MANT_BITS) + mant
    shift = exp - _MANT_BITS
    if shift >= 0:
        return numerator << shift
    # Bytes with a sub-grid exponent are not produced by int_to_byte4 but are
    # decoded sensibly for direct callers.
    return int(round(numerator / float(1 << -shift)))


# ---------------------------------------------------------------------------
# Small helpers / validation
# ---------------------------------------------------------------------------

def _round6(val):
    """Round to 6 decimals, normalizing ``-0.0`` to ``0.0``."""
    r = round(float(val), 6)
    return 0.0 if r == 0.0 else r


def _is_number(value):
    """True for real, finite int/float values (booleans excluded)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_int(value):
    """True for plain integers (booleans excluded)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _coerce_int(value, label):
    """Coerce a JSON integer-ish value (int or integral float) to int."""
    if _is_int(value):
        return value
    if _is_number(value) and float(value).is_integer():
        return int(value)
    raise RankError(f"{label} must be an integer")


def _require_dict(value, label):
    if not isinstance(value, dict):
        raise RankError(f"{label} must be a JSON object")
    return value


def _parse_number(cfg, key, default, *, minimum=None, maximum=None, strict_int=False):
    """Read and range-check a numeric config entry."""
    if key not in cfg or cfg[key] is None:
        return default
    raw = cfg[key]
    if strict_int:
        value = _coerce_int(raw, key)
    else:
        if not _is_number(raw):
            raise RankError(f"{key} must be a finite number")
        value = float(raw)
    if minimum is not None and value < minimum:
        raise RankError(f"{key} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise RankError(f"{key} must be <= {maximum}")
    return value


def _cosine_similarity(vec_a, vec_b):
    """Cosine similarity with explicit zero-vector safety.

    A missing vector or a zero vector yields similarity ``0.0`` instead of
    raising a division-by-zero / producing NaN.
    """
    if not vec_a or not vec_b:
        return 0.0
    dot = 0.0
    norm_a_sq = 0.0
    norm_b_sq = 0.0
    for x, y in zip(vec_a, vec_b):
        dot += x * y
        norm_a_sq += x * x
        norm_b_sq += y * y
    if norm_a_sq == 0.0 or norm_b_sq == 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a_sq) * math.sqrt(norm_b_sq))


def _competition_ranks(entries):
    """Assign 1-based competition ranks (``1, 2, 2, 4``) in place.

    ``entries`` must already be sorted by descending score and each entry must
    carry its rounded ``"score"``.  Equal rounded scores share the rank of
    the first occurrence; the next distinct score skips positions.
    """
    previous_score = None
    rank = 0
    for position, entry in enumerate(entries, start=1):
        score = entry["score"]
        if score != previous_score:
            rank = position
            previous_score = score
        entry["rank"] = rank
    return entries


# ---------------------------------------------------------------------------
# BM25 (Lucene BM25Similarity semantics)
# ---------------------------------------------------------------------------

def _build_bm25(docs, query, k1, b):
    """Return ``(bm25_ranking, avgdl)`` using Lucene's BM25 formula."""
    n_docs = len(docs)
    avgdl = sum(d["length"] for d in docs) / float(n_docs)

    # Lucene BM25Similarity.idf: log(1 + (N - df + 0.5) / (df + 0.5)).
    idf_map = {}
    for term in dict.fromkeys(query):  # unique terms, preserve query order
        df = sum(1 for d in docs if d["tf"].get(term, 0) > 0)
        if df > 0:
            idf_map[term] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
        else:
            # Term absent from the corpus: no document can match it.
            idf_map[term] = 0.0

    scored = []
    for doc in docs:
        doc_id = doc["doc_id"]
        quant_len = doc["quantized_length"]
        score = 0.0
        for term in query:  # duplicates in the query accumulate
            tf = doc["tf"].get(term, 0)
            if tf <= 0:
                continue
            idf = idf_map[term]
            if idf == 0.0:
                continue
            # Lucene length norm component: k1 * (1 - b + b * dl / avgdl)
            length_norm = 1.0 - b + b * quant_len / avgdl
            term_score = idf * (tf * (k1 + 1.0)) / (tf + k1 * length_norm)
            score += term_score
        if score > 0.0:
            scored.append((doc_id, score))

    scored.sort(key=lambda item: (-item[1], item[0]))
    ranking = [
        {"doc_id": doc_id, "rank": idx, "score": _round6(score)}
        for idx, (doc_id, score) in enumerate(scored, start=1)
    ]
    return ranking, avgdl


# ---------------------------------------------------------------------------
# Reciprocal Rank Fusion
# ---------------------------------------------------------------------------

def _rrf_fuse(bm25_ranking, extra_routes, rrf_k, bm25_weight):
    """Fuse routes with weighted RRF and return a competition-ranked list."""
    fused = {}

    def add_route(doc_ids, weight):
        for position, doc_id in enumerate(doc_ids, start=1):
            contribution = weight / (rrf_k + position)
            fused[doc_id] = fused.get(doc_id, 0.0) + contribution

    add_route([item["doc_id"] for item in bm25_ranking], bm25_weight)
    for route in extra_routes:
        add_route([item["doc_id"] for item in route["ranking"]], route["weight"])

    ordered = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
    ranking = [
        {"doc_id": doc_id, "rank": 0, "score": _round6(score)}
        for doc_id, score in ordered
    ]
    _competition_ranks(ranking)
    return ranking


# ---------------------------------------------------------------------------
# MMR reranking
# ---------------------------------------------------------------------------

def _mmr_rerank(rrf_ranking, embeddings, lambda_param, top_k):
    """Greedy Maximal Marginal Relevance selection.

    Relevance is min-max normalized RRF score (constant relevance maps to
    ``1.0``).  Similarity is zero-vector-safe cosine.  At each step the
    candidate maximizing ``lambda * rel - (1-lambda) * max_sim`` is chosen;
    exact criterion ties are broken by ``doc_id`` ascending.
    """
    if not rrf_ranking:
        return []

    candidate_ids = [item["doc_id"] for item in rrf_ranking]
    raw_relevance = [item["score"] for item in rrf_ranking]

    rel_min = min(raw_relevance)
    rel_max = max(raw_relevance)
    if rel_max == rel_min:
        relevance = {doc_id: 1.0 for doc_id in candidate_ids}
    else:
        span = rel_max - rel_min
        relevance = {
            doc_id: (score - rel_min) / span
            for doc_id, score in zip(candidate_ids, raw_relevance)
        }

    selected_ids = []
    selected_vectors = []
    final = []
    remaining = list(candidate_ids)

    while remaining and len(selected_ids) < top_k:
        best_id = None
        best_value = None
        for doc_id in remaining:
            vector = embeddings.get(doc_id)
            max_similarity = 0.0
            for chosen_vector in selected_vectors:
                sim = _cosine_similarity(vector, chosen_vector)
                if sim > max_similarity:
                    max_similarity = sim
            mmr_value = lambda_param * relevance[doc_id] - (1.0 - lambda_param) * max_similarity
            if (
                best_value is None
                or mmr_value > best_value
                or (mmr_value == best_value and doc_id < best_id)
            ):
                best_value = mmr_value
                best_id = doc_id
        remaining.remove(best_id)
        selected_ids.append(best_id)
        selected_vectors.append(embeddings.get(best_id))
        final.append(
            {
                "doc_id": best_id,
                "rank": len(final) + 1,
                "score": _round6(best_value),
            }
        )
    return final


# ---------------------------------------------------------------------------
# Payload parsing / validation
# ---------------------------------------------------------------------------

def _parse_corpus(corpus):
    if not isinstance(corpus, list) or not corpus:
        raise RankError("corpus must be a non-empty list")
    docs = []
    seen_ids = set()
    embedding_dim = None
    embeddings = {}
    for index, item in enumerate(corpus):
        if not isinstance(item, dict):
            raise RankError(f"corpus[{index}] must be a JSON object")
        doc_id = item.get("doc_id")
        if not isinstance(doc_id, str):
            raise RankError(f"corpus[{index}].doc_id must be a string")
        if doc_id in seen_ids:
            raise RankError(f"duplicate corpus doc_id: {doc_id!r}")
        seen_ids.add(doc_id)

        if "term_freqs" in item and item["term_freqs"] is not None:
            term_freqs = item["term_freqs"]
            if not isinstance(term_freqs, dict):
                raise RankError(f"corpus[{index}].term_freqs must be an object")
            tf = Counter()
            for term, freq in term_freqs.items():
                if not isinstance(term, str):
                    raise RankError(f"corpus[{index}].term_freqs keys must be strings")
                if not _is_int(freq) or freq < 0:
                    raise RankError(f"corpus[{index}].term_freqs[{term!r}] must be a non-negative integer")
                tf[term] = freq
        else:
            tokens = item.get("tokens", [])
            if tokens is None:
                tokens = []
            if not isinstance(tokens, list) or not all(isinstance(tok, str) for tok in tokens):
                raise RankError(f"corpus[{index}].tokens must be a list of strings")
            tf = Counter(tokens)

        tf_total = sum(tf.values())

        if "length" in item and item["length"] is not None:
            length = _coerce_int(item["length"], f"corpus[{index}].length")
            if not (1 <= length <= _INT32_MAX):
                raise RankError(f"corpus[{index}].length must be in [1, 2147483647]")
            if length < tf_total:
                raise RankError(f"corpus[{index}].length must be >= sum(term frequencies)")
        else:
            length = tf_total
            if length < 1:
                # A document with no tokens and no explicit length is invalid.
                raise RankError(f"corpus[{index}] has no terms and no positive length")

        norm_byte = int_to_byte4(length)
        quantized_length = byte4_to_int(norm_byte)

        embedding = item.get("embedding")
        if embedding is not None:
            if not isinstance(embedding, list) or not embedding:
                raise RankError(f"corpus[{index}].embedding must be a non-empty list of finite numbers")
            for component in embedding:
                if not _is_number(component):
                    raise RankError(f"corpus[{index}].embedding components must be finite numbers")
            if embedding_dim is None:
                embedding_dim = len(embedding)
            elif len(embedding) != embedding_dim:
                raise RankError(f"corpus[{index}].embedding dimension mismatch")
            embeddings[doc_id] = [float(x) for x in embedding]
        else:
            embeddings[doc_id] = None

        docs.append(
            {
                "doc_id": doc_id,
                "tf": tf,
                "length": length,
                "norm_byte": norm_byte,
                "quantized_length": quantized_length,
            }
        )
    return docs, embeddings


def _parse_extra_rankings(extra, known_ids):
    if extra is None:
        return []
    if not isinstance(extra, list):
        raise RankError("extra_rankings must be a list")
    routes = []
    for route_index, route in enumerate(extra):
        if not isinstance(route, dict):
            raise RankError(f"extra_rankings[{route_index}] must be an object")
        name = route.get("name", f"route_{route_index}")
        if not isinstance(name, str):
            raise RankError(f"extra_rankings[{route_index}].name must be a string")
        weight = _parse_number(route, "weight", 1.0, minimum=0.0)
        ranking = route.get("ranking")
        if not isinstance(ranking, list):
            raise RankError(f"extra_rankings[{route_index}].ranking must be a list")
        seen = set()
        parsed_ranking = []
        for entry_index, entry in enumerate(ranking):
            if not isinstance(entry, dict):
                raise RankError(f"extra_rankings[{route_index}].ranking[{entry_index}] must be an object")
            doc_id = entry.get("doc_id")
            if not isinstance(doc_id, str):
                raise RankError(f"extra_rankings[{route_index}].ranking[{entry_index}].doc_id must be a string")
            if doc_id not in known_ids:
                raise RankError(
                    f"extra_rankings[{route_index}] references unknown doc_id {doc_id!r}"
                )
            if doc_id in seen:
                raise RankError(
                    f"extra_rankings[{route_index}] contains duplicate doc_id {doc_id!r}"
                )
            seen.add(doc_id)
            score = entry.get("score")
            if score is not None and not _is_number(score):
                raise RankError(
                    f"extra_rankings[{route_index}].ranking[{entry_index}].score must be a finite number"
                )
            parsed_ranking.append({"doc_id": doc_id, "score": score})
        routes.append({"name": name, "weight": weight, "ranking": parsed_ranking})
    return routes


def rank_case(payload, default_name="case"):
    """Rank one case payload and return the JSON-serializable result dict.

    Invalid payloads raise :class:`RankError`; the CLI turns those into
    ``valid: false`` result objects.
    """
    if not isinstance(payload, dict):
        raise RankError("Case payload must be a JSON object")

    name = payload.get("name")
    if isinstance(name, str) and name.strip():
        name = name.strip()
    else:
        name = default_name

    query = payload.get("query")
    if not isinstance(query, list) or not query:
        raise RankError("query must be a non-empty list of term strings")
    if not all(isinstance(term, str) for term in query):
        raise RankError("query must be a list of term strings")

    corpus = payload.get("corpus")
    docs, embeddings = _parse_corpus(corpus)
    known_ids = {d["doc_id"] for d in docs}

    bm25_raw = payload.get("bm25")
    bm25_cfg = _require_dict(bm25_raw, "bm25") if bm25_raw is not None else {}
    k1 = _parse_number(bm25_cfg, "k1", 1.2, minimum=0.0)
    b = _parse_number(bm25_cfg, "b", 0.75, minimum=0.0, maximum=1.0)

    extra_routes = _parse_extra_rankings(payload.get("extra_rankings"), known_ids)

    rrf_raw = payload.get("rrf")
    rrf_cfg = _require_dict(rrf_raw, "rrf") if rrf_raw is not None else {}
    rrf_k = _parse_positive(rrf_cfg, "k", 60.0)
    bm25_weight = _parse_number(rrf_cfg, "bm25_weight", 1.0, minimum=0.0)

    mmr_raw = payload.get("mmr")
    mmr_cfg = _require_dict(mmr_raw, "mmr") if mmr_raw is not None else {}
    mmr_enabled = mmr_cfg.get("enabled", False)
    if not isinstance(mmr_enabled, bool):
        raise RankError("mmr.enabled must be a boolean")
    mmr_lambda = _parse_number(mmr_cfg, "lambda", 0.5, minimum=0.0, maximum=1.0)
    mmr_top_k = _parse_number(mmr_cfg, "top_k", 1, minimum=1, strict_int=True)

    bm25_ranking, avgdl = _build_bm25(docs, query, k1, b)
    rrf_ranking = _rrf_fuse(bm25_ranking, extra_routes, rrf_k, bm25_weight)

    if mmr_enabled:
        final_ranking = _mmr_rerank(rrf_ranking, embeddings, mmr_lambda, mmr_top_k)
    else:
        final_ranking = [dict(entry) for entry in rrf_ranking[:mmr_top_k]]

    return {
        "name": name,
        "valid": True,
        "error": None,
        "avgdl": _round6(avgdl),
        "docs_meta": [
            {
                "doc_id": d["doc_id"],
                "length": d["length"],
                "norm_byte": d["norm_byte"],
                "quantized_length": d["quantized_length"],
            }
            for d in docs
        ],
        "bm25_ranking": bm25_ranking,
        "rrf_ranking": rrf_ranking,
        "final_ranking": final_ranking,
    }


def _parse_positive(cfg, key, default):
    value = _parse_number(cfg, key, default)
    if value <= 0.0:
        raise RankError(f"{key} must be > 0")
    return value
