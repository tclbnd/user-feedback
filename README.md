# bm25hybrid

Zero-dependency Python 3.9 hybrid ranker implementing **Apache Lucene BM25Similarity** (`SmallFloat` 8-bit length norm), **Reciprocal Rank Fusion (RRF)**, and **Maximal Marginal Relevance (MMR)** reranking.

## Layout

- `bm25hybrid/__init__.py`, `bm25hybrid/ranker.py`: Exports `rank_case`, `int_to_byte4`, `byte4_to_int`, `RankError`.
- `rag_rank.py`: CLI; `fixtures/`: JSON cases; `tests/test_bm25hybrid.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B rag_rank.py fixtures/simple_bm25.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

Input object fields:
- `name` (optional): defaults to file stem; `query`: non-empty list of term strings (exact match; duplicates accumulate).
- `corpus`: non-empty list of docs with unique `doc_id`, `tokens` or `term_freqs` (`{term: int}`), optional int `length` (`1..2147483647`, `>= sum(tf)`, defaults to token count), optional `embedding` (same-dim finite float list).
- `bm25` (optional): `{"k1": 1.2, "b": 0.75}` (`k1 >= 0`, `0 <= b <= 1`).
- `extra_rankings` (optional): list of `{"name": str, "weight": >=0, "ranking": [{"doc_id": str, "score": float}]}` (unique known `doc_id`s per list).
- `rrf` (optional): `{"k": 60, "bm25_weight": 1.0}` (`k > 0`, `bm25_weight >= 0`).
- `mmr` (optional): `{"enabled": false, "lambda": 0.5, "top_k": <int>=1}` (`0 <= lambda <= 1`).

## Output Contract

```json
[{
  "name": "simple_bm25", "valid": true, "error": null, "avgdl": 5.0,
  "docs_meta": [{"doc_id": "d1", "length": 4, "norm_byte": 4, "quantized_length": 4}],
  "bm25_ranking": [{"doc_id": "d1", "rank": 1, "score": 0.876543}],
  "rrf_ranking": [{"doc_id": "d1", "rank": 1, "score": 0.016393}],
  "final_ranking": [{"doc_id": "d1", "rank": 1, "score": 0.016393}]
}]
```

- `bm25_ranking`: positive hits by score desc, `doc_id` asc (Lucene `BM25Similarity` + `SmallFloat` norm, `avgdl` from raw lengths).
- `rrf_ranking`: union of positive BM25 and `extra_rankings`, 1-based competition ranks (`1, 2, 2, 4`) on ties, sorted by score desc, `doc_id` asc.
- `final_ranking`: top `top_k` of `rrf_ranking` if `mmr.enabled` is `false`; else greedy MMR with min-max normalized RRF relevance (`1.0` if equal) and zero-vector-safe cosine similarity, ties by `doc_id` asc.
- Scores and `avgdl` round to 6 decimals (`-0.0` -> `0.0`). Invalid case: `valid: false`, non-empty `error`, `avgdl: null`, empty lists.
