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
- ADC follows Meta Faiss `IndexIVFPQ` / `PQDecoderGeneric` semantics for `nbits=4/8`, `L2`/`IP`, and `by_residual`; the exact score formulas are below.
- `hits` returns up to `top_k` candidates (`L2` asc / `IP` desc; ties by `doc_id` codepoint asc, then `list_id` asc); `-0` normalizes to `0`.
- Invalid case: `{"name": "...", "valid": false, "error": "<msg>", "results": []}`.

### Scoring details

For a query `q` and a probed list `l` with coarse centroid `c_l` and coarse score `cs_l` (`||q-c_l||²` for `L2`, `q·c_l` for `IP`):

1. Every centroid is coarse-scored; the top `min(nprobe, nlist)` lists enter `probed_lists` in ranking order.
2. The ADC table vector is `v = q - c_l` when `by_residual` is `true` (the PQ codes encode the document residual), otherwise `v = q`.
3. Per subspace `m` and PQ code `k` (`0 <= k < 2^nbits`):
   - `L2`: `T[m,k] = Σ_j (v[m*d/M+j] - codebooks[m][k][j])²`
   - `IP`: `T[m,k] = Σ_j v[m*d/M+j] * codebooks[m][k][j]`
4. Codes are unpacked in Faiss `PQDecoderGeneric` bit order: `nbits=8` reads one byte per subspace; `nbits=4` reads LSB-first bits, i.e. the low nibble of each byte first and the high nibble next (little-endian nibble order). The candidate ADC term is `adc = Σ_m T[m, code_m]`.
5. Final hit score:
   - `L2`: `score = adc` (in residual mode this is the residual squared error `||(q-c_l) - r̂||²`).
   - `IP`: `score = adc + cs_l`, accumulating the coarse-cluster inner-product bias `q·c_l` onto the asymmetric lookup term.

For the shipped `fixtures/residual_ip_nb4.json` (IP + residual + nbits=4, `nprobe=2`), the golden ordering is `q_pos`: `a0=3.875 > a1=3.5 > b0=b1=2.625 > b2=0.875` (`top_k=4` returns `a0,a1,b0,b1`), and `q_alt`: `c1=3.9375 > c0=3.3125`.

## Testing

```bash
npm test                 # runs `node --test tests/test_ivfpq.mjs`
node --test tests/test_ivfpq.mjs
```

The suite keeps the original `flat_l2_nb8` regression and adds: the `residual_ip_nb4` golden output and CLI exit code, strict Base64 decoding, 4-bit little-endian nibble packing (including odd `M=3`), residual L2 per-centroid subtraction, `nprobe` truncation with metric direction and tie-breaks, doc-id/list-id candidate tie-breaks, the `codebooks_f32_b64` layout for `nbits=4`, the full validation table, and CLI exit codes `0/1/2` plus multi-file aggregation.
