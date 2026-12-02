# jsonpatchai

Zero-dependency Python 3.9 atomic Agent state transaction engine implementing RFC 6901 (JSON Pointer), RFC 6902 (JSON Patch), and RFC 7396 (JSON Merge Patch).

## Capabilities

- **RFC 6901 pointers**: empty pointer (`""` = whole document), `/` = empty-string member, strict `~0`/`~1` escaping (`/a~1b` -> key `a/b`, `/~01` -> key `~1`), malformed escapes rejected.
- **Strict array indices**: canonical decimal indices only (no leading zeros, signs, whitespace or floats); out-of-range reads/replaces/removes fail; `-` is accepted solely as the final token of an `add` (append / end insert) and as an add target of `copy`/`move`.
- **RFC 6902 six operations**: `add` (object member create/replace, array insert/append, root swap), `remove`, `replace`, `move` (remove-then-add sequential semantics, including array index shifts), `copy` (deep, isolated copy), and `test` (JSON data-model equality: `1 == 1.0` but `true != 1`).
- **Atomic transactions**: every `json_patch` runs on a private deep copy; a failure at any step raises `PatchError(step=<0-based index>)` and `evaluate_case` restores the pre-transaction snapshot, recording `committed: false`, `failed_step` and a non-empty `error`. The reported `state_sha256_prefix` is the fingerprint of the rolled-back state.
- **RFC 7396 merge patch**: recursive object merge; `null` deletes members (also inside newly created objects); arrays, scalars and top-level `null` overwrite wholesale. Inputs are never mutated.

## Layout

- `jsonpatchai/__init__.py`, `jsonpatchai/engine.py`: Exports `apply_json_patch`, `apply_merge_patch`, `evaluate_case`, `PatchError`, plus `parse_json_pointer`, `json_equal`, `state_fingerprint`.
- `patch_state.py`: CLI; `fixtures/`: JSON cases; `tests/test_patch.py`: `unittest` suite (RFC examples, edge cases, rollback and CLI contract).

## CLI

```bash
python3 -B patch_state.py fixtures/agent_tx_workflow.json
python3 -B patch_state.py fixtures/basic_update.json fixtures/agent_tx_workflow.json
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all case files load validly (a transaction that rolls back is still a valid case), `1` if any case file is malformed or not a JSON object, `2` if no args.

The flagship fixture exercises pointer escaping + all six operations in `tx-rfc6901-6902` (commits), a two-step patch whose second `test` (`true` vs `1`) fails in `tx-atomic-rollback` (whole-transaction rollback; the step-0 `/a~1b` write is undone), and an RFC 7396 merge in `tx-merge-7396` (`meta.stale: null` deleted, `meta.tags` array overwritten, `extra.nested_null: null` removed). Expected summary: `committed_count: 2`, `rolled_back_count: 1`, rollback `failed_step: 1`, final fingerprint `0b53f6ff2af8a02c`.

## Tests

```bash
python3 -B -m unittest discover -s tests -v
```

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
