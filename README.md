# cdcsync

Zero-dependency Python 3.9 RAG knowledge-base incremental synchronizer featuring deterministic Gear rolling-hash Content-Defined Chunking (CDC) over UTF-8 byte streams, global chunk deduplication with reference counting, and minimal vector-index upsert/delete sync planning.

## Layout

- `cdcsync/__init__.py`, `cdcsync/chunker.py`, `cdcsync/planner.py`: Exports `CDCSyncError`, `GEAR_TABLE`, `chunk_bytes`, `chunk_text`, `build_snapshot`, `plan_sync`, `evaluate_case`.
- `cdc_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_sync.json`, `strict_sync.json`); `tests/test_cdcsync.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B cdc_check.py fixtures/basic_sync.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional non-empty `str`, defaults to file stem).
- `operations` (non-empty `list[dict]`): each item specifies an `"op"` in `("chunk", "snapshot", "sync")`.

## Deterministic Gear CDC Specification

### Config Contract
All integer fields reject booleans (`isinstance(v, bool)` raises `CDCSyncError`) and floats:
- `min_size` (optional `int`, default `64`): minimum chunk size in bytes.
- `max_size` (optional `int`, default `512`): maximum chunk size in bytes.
- `mask_bits` (optional `int`, default `7`): bit width for rolling fingerprint cut mask.
- Constraints: `0 < min_size <= max_size` and `1 <= mask_bits <= 31`.

### Deterministic 256-Entry Gear Table
`GEAR_TABLE` is a 256-element tuple of unsigned 32-bit integers deterministically derived from SHA-256:

```python
GEAR_TABLE = tuple(
    int.from_bytes(hashlib.sha256(f"cdcsync-gear-v1:{b}".encode("ascii")).digest()[:4], "big")
    for b in range(256)
)
```

### UTF-8 Byte-Stream Chunking (`chunk_bytes` / `chunk_text`)
- Text content MUST first be encoded to raw UTF-8 bytes (`content.encode("utf-8")`); chunking never splits by Unicode code-point counts.
- If `len(data) == 0`, return `[]`.
- Set `mask = (1 << mask_bits) - 1`, `start = 0`, `n = len(data)`.
- Repeat while `start < n`:
  1. If `n - start <= min_size`, set `end = n` (final chunk).
  2. Otherwise, set `limit = min(start + max_size, n)`, `fp = 0`, `end = limit`, and iterate `pos` from `start` through `limit - 1`:
     - Update `fp = ((fp << 1) + GEAR_TABLE[data[pos]]) & 0xFFFFFFFF`.
     - If `(pos - start + 1) >= min_size` and `(fp & mask) == 0`: set `end = pos + 1` and stop scanning.
  3. Emit chunk `{"index": idx, "offset": start, "size": end - start, "hash": hashlib.sha256(data[start:end]).hexdigest()}`.
  4. Advance `start = end`.

Because `fp` is a 32-bit left-shifting rolling window, inserting or deleting a small span in the middle of a document only disturbs 1–2 local chunks, while subsequent chunk boundaries and SHA-256 fingerprints re-synchronize and remain reusable.

## Operations Contract

Document item schema: `{"doc_id": non_empty_str, "content": str}`. Within any document list (`documents`, `prev_documents`, `next_documents`), `doc_id` MUST be unique (duplicates raise `CDCSyncError`). Empty lists and empty document contents (`""`) are allowed.

### 1. `chunk`
Input: `{"op": "chunk", "content": str, "config"?: dict}`.
Output:
```json
{"op": "chunk", "byte_length": 420, "chunk_count": 3, "unique_chunk_count": 3, "chunks": [{"index": 0, "offset": 0, "size": 150, "hash": "..."}]}
```

### 2. `snapshot`
Input: `{"op": "snapshot", "documents": list[dict], "config"?: dict}`.
- Builds chunk lists for every document and global fingerprint reference counts `ref_counts[h]` across all chunk occurrences in all documents (including repeated chunks within the same document or shared across documents).
- `dedup_ratio`: `0.0` if `total_chunks == 0`, else `round((total_chunks - unique_chunks) / total_chunks, 6)`.
- Output `documents` map (keys sorted by `doc_id`) and `ref_counts` map (keys sorted by `hash`):
```json
{"op": "snapshot", "document_count": 2, "total_bytes": 800, "total_chunks": 5, "unique_chunks": 4, "dedup_ratio": 0.2, "documents": {"d1": {"byte_length": 400, "chunk_hashes": ["..."]}}, "ref_counts": {"...": 2}}
```

### 3. `sync`
Input: `{"op": "sync", "prev_documents": list[dict], "next_documents": list[dict], "config"?: dict}`.
- Builds `prev_snap` and `next_snap` with the same `config`.
- Let `prev_hashes = set(prev_snap.ref_counts)` and `next_hashes = set(next_snap.ref_counts)`.
- **`chunks_to_embed`**: unique hashes in `next_hashes - prev_hashes` sorted ascending by `hash` (every newly introduced fingerprint appears **at most once**, even when shared across multiple documents or repeated inside one document). Each item is `{"hash": h, "size": byte_len, "ref_count": next_ref_counts[h], "doc_ids": sorted_unique_doc_ids}`.
- **`chunks_to_delete`**: sorted list of hashes in `prev_hashes - next_hashes` (only hashes whose global reference count drops to `0` in `next_snap`; shared chunks still referenced by any surviving document are never deleted).
- **`doc_updates`**: covers `sorted(prev_doc_ids | next_doc_ids)`. Action is:
  - `"added"`: only in `next_documents`,
  - `"deleted"`: only in `prev_documents` (`chunk_hashes: []`),
  - `"unchanged"`: in both with identical `chunk_hashes` list,
  - `"modified"`: in both with differing `chunk_hashes` list.
  For each document, using multiset `Counter` counts `prev_c` and `next_c`: `reused_chunk_count = sum((prev_c & next_c).values())`, `new_chunk_count = len(next_hashes_list) - reused_chunk_count`, `removed_chunk_count = len(prev_hashes_list) - reused_chunk_count`.
- **`written_doc_ids`**: sorted list of `doc_id`s with `action != "unchanged"` (unchanged documents trigger no metadata writes).
- **Reuse & savings metrics** (rounded to 6 decimals):
  - `reused_unique_chunks`: `len(prev_hashes & next_hashes)`.
  - `reused_bytes`: sum of `chunk["size"]` over all chunk occurrences in `next_documents` whose `hash in prev_hashes`.
  - `byte_reuse_ratio`: `0.0` if `next_total_bytes == 0`, else `round(reused_bytes / next_total_bytes, 6)`.
  - `embed_savings_ratio`: `0.0` if `next_total_chunks == 0`, else `round((next_total_chunks - len(chunks_to_embed)) / next_total_chunks, 6)`.

## Output Contract

```json
[{
  "name": "basic_sync",
  "valid": true,
  "error": null,
  "results": [
    {"op": "sync", "prev_doc_count": 1, "next_doc_count": 2, "next_total_bytes": 68, "next_total_chunks": 2, "next_unique_chunks": 2, "reused_unique_chunks": 1, "reused_bytes": 33, "byte_reuse_ratio": 0.485294, "embed_savings_ratio": 0.5, "written_doc_ids": ["doc2"], "chunks_to_embed": [{"hash": "...", "size": 35, "ref_count": 1, "doc_ids": ["doc2"]}], "chunks_to_delete": [], "doc_updates": [...], "next_ref_counts": {"...": 1}}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
