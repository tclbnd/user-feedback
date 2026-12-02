# jsonpatchai

Zero-dependency Python 3.9 atomic Agent state transaction engine implementing RFC 6901 (JSON Pointer), RFC 6902 (JSON Patch), and RFC 7396 (JSON Merge Patch).

## Layout

- `jsonpatchai/__init__.py`, `jsonpatchai/engine.py`: Exports `apply_json_patch`, `apply_merge_patch`, `evaluate_case`, `PatchError`.
- `patch_state.py`: CLI; `fixtures/`: JSON cases; `tests/test_patch.py`: `unittest` suite.

## CLI

```bash
python3 -B patch_state.py fixtures/basic_update.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all case files load validly, `1` if any case file is malformed, `2` if no args.

## Input & Contract

Each case JSON is an object with optional `name` (defaults to stem), `initial_state` (any JSON value), and `transactions` (array of `{ "id": "<str>", "mode": "json_patch" | "merge_patch", "patch": <json> }`).

- `json_patch` transactions execute atomically per RFC 6901 + RFC 6902: if any step fails, the entire transaction rolls back to the pre-transaction state and records `committed: false`, `failed_step` (0-based step index or `null`), and a non-empty `error`.
- `merge_patch` transactions apply RFC 7396 semantics and commit the resulting state.
- `state_sha256_prefix` / `final_sha256_prefix`: first 16 lowercase hex chars of SHA-256 over canonical JSON (`sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`).

Valid report:

```json
{
  "name": "basic_update",
  "valid": true,
  "error": null,
  "committed_count": 2,
  "rolled_back_count": 0,
  "results": [
    { "id": "tx-1", "mode": "json_patch", "committed": true, "failed_step": null, "error": null, "state_sha256_prefix": "0123456789abcdef" }
  ],
  "final_state": { "status": "running", "step": 2 },
  "final_sha256_prefix": "0123456789abcdef"
}
```

- Invalid case file report: `{ "name": "...", "valid": false, "error": "<message>", "committed_count": 0, "rolled_back_count": 0, "results": [], "final_state": null, "final_sha256_prefix": null }`.
