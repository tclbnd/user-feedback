# batchctl

Zero-dependency Python 3.9 LLM offline batch JSONL validator, UTF-8 byte/count shard packer, incremental resume planner, and out-of-order `custom_id` reconciliation engine.

## Layout

- `batchctl/__init__.py`, `batchctl/packer.py`, `batchctl/reconcile.py`: Exports `BatchError`, `validate_record`, `pack_batch`, `reconcile_results`, `run_workflow`, `evaluate_case`.
- `batch_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_batch.json`, `strict_batch.json`); `tests/test_batchctl.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B batch_check.py fixtures/basic_batch.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `pack`: `{"op": "pack", "jsonl"?: str, "jsonl_lines"?: list[str], "mode"?: "strict"|"quarantine", "max_shard_bytes"?: int, "max_requests_per_shard"?: int, "allowed_urls"?: list[str], "completed_ids"?: list[str]}`. Exactly one of `jsonl` or `jsonl_lines` must be provided. Defaults: `mode="strict"`, `max_shard_bytes=65536`, `max_requests_per_shard=50000`, `allowed_urls=["/v1/chat/completions", "/v1/embeddings"]`, `completed_ids=[]`.
  - `reconcile`: `{"op": "reconcile", "input_ids": list[str], "response_files": list[str], "error_files"?: list[str]}`.
  - `workflow`: runs `pack` on the input, then (if `initial_pack.status != "failed"`) runs `reconcile` against the packed `custom_ids` in shard order, then runs an incremental `pack` using succeeded IDs as `completed_ids` to emit `retry_pack`.

Schema validation rejects invalid case/operation types, unknown `op`, missing or ambiguous `jsonl`/`jsonl_lines`, invalid `mode`, non-positive or boolean `max_shard_bytes`/`max_requests_per_shard`, empty/invalid `allowed_urls` (each must start with `"/"`), non-`list[str]` `completed_ids`/`response_files`/`error_files`, and empty or duplicate `input_ids`. Invalid cases return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## Core Specification

### 1. Per-Line JSONL Request Validation
When `jsonl` is given, split lines via `jsonl.splitlines()` (1-based line numbers; blank interior lines fail with `"invalid_json"`). Validate each line in order:
1. Valid JSON (`"invalid_json"`) whose top-level value is a JSON object (`"not_object"`).
2. `custom_id`: string matching `^[\x21-\x7e]{1,64}$` (1..64 printable non-whitespace ASCII characters; else `"invalid_custom_id"`).
3. `method`: strictly `"POST"` (`"invalid_method"`).
4. `url`: string present in `allowed_urls` (`"disallowed_url"`).
5. `body`: `dict` containing a non-empty non-whitespace string `model` (`"invalid_body"`).
6. Endpoint-specific `body` validation (`"invalid_endpoint_body"`):
   - `/v1/chat/completions`: `messages` must be a non-empty `list` of `dict`s; each message has `role in {"system", "user", "assistant", "tool"}` and `content` as `str` or `list` (`content: null` is allowed only when `role == "assistant"` and `tool_calls` is a non-empty `list`). Optional `max_tokens` (when not `null`) must be a non-boolean positive `int`.
   - `/v1/embeddings`: `input` must be a non-empty `str`, a non-empty `list` of non-empty `str`, or a non-empty `list` of non-boolean `int`.
7. Global `custom_id` uniqueness: checked for every structurally valid record across the entire batch; subsequent occurrences fail with `"duplicate_custom_id"` even if the first occurrence was skipped via `completed_ids`.
8. Incremental resume filter: if `custom_id` is in `completed_ids`, record it in `skipped_completed_ids` and skip sharding (it does not consume shard quota or trigger byte-limit errors).
9. Canonical record serialization & single-record byte cap: encode each remaining valid record as `json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"` and measure `len(encoded.encode("utf-8"))`. If this exceeds `max_shard_bytes`, reject with `"record_exceeds_max_bytes"` — never truncate a record.

### 2. `strict` vs `quarantine` Modes & Sequential Sharding
- Error entry schema: `{"line": int, "custom_id": str|null, "code": str, "message": str}`.
- In `strict` mode: any error fails the batch (`status: "failed"`, `shards: []`, errors listed in `errors`, `quarantined: []`, `summary.packed_records: 0`, `summary.shard_count: 0`, `summary.total_bytes: 0`).
- In `quarantine` mode: invalid lines are placed in `quarantined` (`errors: []`) and remaining valid records are packed (`status: "partial"` when quarantined is non-empty, else `"ok"`).
- Sequential shard packing: iterate valid unpacked records in input order. Start a new shard whenever appending the record would make `request_count > max_requests_per_shard` or `byte_size + rec_bytes > max_shard_bytes`. Each shard object contains `shard_index` (0-based), `request_count`, `byte_size`, `custom_ids`, and `jsonl`.

### 3. Out-of-Order Result & Error Reconciliation
Scan all `response_files` (`source: "response"`) followed by `error_files` (`source: "error"`), parsing each file's `splitlines()` with 1-based line numbers:
- Lines that fail JSON decoding, are not objects, lack a non-empty string `custom_id`, or have `error: null` without a valid dict `response` carrying a strict-int `status_code` are appended to `malformed_lines` (`{"source", "file_index", "line", "message"}`) and do not claim a `custom_id` slot.
- Records whose `custom_id` is not in `input_ids` are recorded once in `orphan_ids` (first-seen order).
- Duplicate valid receipts for an already-seen `custom_id` (within or across `response_files` and `error_files`) use **first-wins**: keep the first receipt, increment `summary.duplicates`, and add `custom_id` once to `duplicate_ids`.
- Receipt classification:
  - If `error` is non-null or `response` is null: `status: "batch_error"`, `error_code` from `error.code` (fallback `"batch_error"`), `usage: null`.
  - Else if `200 <= status_code < 300`: `status: "succeeded"`, `error_code: null`, `usage` extracted from `response.body.usage` (defaulting missing/invalid `prompt_tokens`/`completion_tokens` to `0`, and missing `total_tokens` to `prompt_tokens + completion_tokens`).
  - Else: `status: "http_error"`, `error_code` from `response.body.error.code` or `type` or `f"http_{status_code}"`, `usage: null`.
- Any `input_id` absent from all files gets `status: "missing"`, `status_code: null`, `error_code: null`, `usage: null`, and is listed in `missing_ids` (original input order).
- Emit `ordered_records` strictly in `input_ids` order, `retry_ids` as all input IDs with `status != "succeeded"` in original order, and aggregated `summary` counts and token totals across succeeded records.

## Output Contract

```json
[{
  "name": "basic_batch",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "pack",
      "mode": "strict",
      "status": "ok",
      "shards": [{"shard_index": 0, "request_count": 2, "byte_size": 212, "custom_ids": ["req-1", "req-2"], "jsonl": "..."}],
      "skipped_completed_ids": [],
      "errors": [],
      "quarantined": [],
      "summary": {"total_lines": 2, "valid_records": 2, "packed_records": 2, "skipped_completed": 0, "error_count": 0, "shard_count": 1, "total_bytes": 212}
    }
  ]
}]
```
