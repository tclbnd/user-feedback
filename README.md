# ivfpqindex

Zero-dependency Node.js (ESM) **Meta Faiss IVF-PQ** searcher supporting `nprobe` coarse probing, `nbits=4/8` PQ decoding, `L2` (squared) and `IP` (inner product) metrics, and `by_residual` ADC lookup tables.

## Layout

- `src/ivfpq.mjs`: Exports `searchIvfpq(indexInput, defaultName)` and `IvfpqError`.
- `bin/ivfpq-search.mjs`: CLI; `fixtures/`: JSON cases; `tests/test_ivfpq.mjs`: `node:test` suite.

## CLI & Input JSON

```bash
node bin/ivfpq-search.mjs fixtures/flat_l2_nb8.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

Input object fields:
- `name` (optional): defaults to file stem; `d`, `M`: positive ints with `d % M === 0`; `nbits`: `4` or `8`.
- `metric`: `"L2"` or `"IP"`; `by_residual`: boolean; `nprobe`, `top_k`: positive ints.
- `coarse_centroids`: non-empty `[nlist][d]` finite number array.
- Codebooks (provide exactly one):
  - `codebooks`: `[M][2^nbits][d/M]` finite number array; or
  - `codebooks_f32_b64`: strict Base64 of little-endian `float32` flat buffer (`M * 2^nbits * (d/M) * 4` bytes).
- `invlists`: `nlist` entries covering `list_id` `0..nlist-1` uniquely, each with `doc_ids` (string array, may be empty) and `codes_b64` (strict Base64, byte length `doc_ids.length * ceil(M * nbits / 8)`).
- `queries`: non-empty list of `{"query_id": str, "vector": [d finite numbers]}`.

## Output Contract

```json
[{
  "name": "flat_l2_nb8", "valid": true, "error": null,
  "metric": "L2", "by_residual": false, "d": 4, "M": 2, "nbits": 8, "nlist": 1, "nprobe": 1,
  "results": [{
    "query_id": "q1", "total_scanned": 2,
    "probed_lists": [{"list_id": 0, "coarse_score": 0.5, "scanned": 2}],
    "hits": [{"doc_id": "d2", "list_id": 0, "score": 0.5}]
  }]
}]
```

- Coarse probing selects `min(nprobe, nlist)` lists (`L2` asc / `IP` desc; ties by `list_id` asc).
- ADC follows Meta Faiss `IndexIVFPQ` / `PQDecoderGeneric` semantics for `nbits=4/8`, `L2`/`IP`, and `by_residual`.
- `hits` returns up to `top_k` candidates (`L2` asc / `IP` desc; ties by `doc_id` codepoint asc, then `list_id` asc); `-0` normalizes to `0`.
- Invalid case: `{"name": "...", "valid": false, "error": "<msg>", "results": []}`.
