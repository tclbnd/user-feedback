# reactchk

Zero-dependency Python 3.9 ReAct / Tool-Use execution trace state-machine validator, loop/oscillation/error circuit-breaker, and backtrack branch compressor.

## Layout

- `reactchk/__init__.py`, `reactchk/validator.py`, `reactchk/compressor.py`: Exports `TraceSchemaError`, `canonical_call_signature`, `validate_trace`, `compress_trace`, `analyze_trace`, `evaluate_case`.
- `react_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_trace.json`, `strict_trace.json`); `tests/test_reactchk.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B react_check.py fixtures/basic_trace.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `config` (optional `dict`):
  - `max_repeat` (`int >= 2`, no `bool`, default `3`): consecutive identical `(tool, canonical_args)` threshold.
  - `max_oscillation_cycles` (`int >= 2`, no `bool`, default `2`): completed period-2 or period-3 alternating cycle threshold.
  - `max_consecutive_errors` (`int >= 1`, no `bool`, default `3`): consecutive `observation` error threshold.
  - `require_final_answer` (`bool`, default `true`): whether traces must end with `final_answer`.
- `operations` (non-empty `list[dict]`):
  - `validate`: `{"op": "validate", "steps": list[dict], "config"?: dict}`.
  - `compress`: `{"op": "compress", "steps": list[dict], "config"?: dict}`.
  - `analyze`: `{"op": "analyze", "steps": list[dict], "config"?: dict}` (combined validation + loop detection + backtrack compression).

## Step Schema, State Machine, Loop Detection & Compression Rules

1. **Step schema validation (case-level `TraceSchemaError` -> `valid: false`, exit `1`)**:
   - `steps` must be a non-empty list of objects with strictly increasing positive integer `step_id` (no `bool`).
   - Supported `type` values:
     - `"thought"`: `content` (`str`), optional unique non-empty `checkpoint_id` (`str`).
     - `"action"`: non-empty `call_id` (`str`), non-empty `tool` (`str`), `args` (`dict` with finite JSON values).
     - `"actions"`: non-empty `calls` (`list` of `{call_id, tool, args}` objects for parallel tool invocation).
     - `"observation"`: non-empty `call_id` (`str`), `status` (`"ok"` | `"error"`), `output` (any finite JSON value).
     - `"backtrack"`: `reason` (`str`), plus **exactly one** of `target_step_id` (`int >= 1`, no `bool`) or `target_checkpoint` (non-empty `str`).
     - `"final_answer"`: `content` (`str`).

2. **ReAct / Tool-Use state machine**:
   - Normal lifecycle: `thought` -> (`action` | `actions`) -> matching `observation`(s) -> `thought` -> ... -> `final_answer`.
   - Parallel `actions` register all `call_id`s into `pending_calls`; observations may arrive in any order, and all pending `call_id`s must be resolved before the next `thought`, `backtrack`, or `final_answer`.
   - Violations recorded as `{"step_id": int|null, "code": str, "message": str}`:
     - `step_after_final_answer`: any step appended after `final_answer`.
     - `unresolved_pending_calls`: `thought` or `final_answer` issued while `pending_calls` is non-empty.
     - `consecutive_thought`: two `thought` steps in a row without an intervening action/backtrack.
     - `action_while_pending`: `action`/`actions` issued while `pending_calls` is non-empty.
     - `action_without_thought`: `action`/`actions` issued when not immediately after a `thought` (or valid `backtrack` to a `thought`).
     - `duplicate_call_id`: reusing any `call_id` already seen in the trace (including inside the same `actions` list or from a reverted branch).
     - `orphan_observation`: `observation` whose `call_id` is not pending (and was not previously resolved).
     - `duplicate_observation`: `observation` for a `call_id` that already received an `observation`.
     - `backtrack_while_pending`: `backtrack` issued while `pending_calls` is non-empty.
     - `invalid_backtrack_target`: `backtrack` target does not exist in the current live stack (e.g., unknown, already reverted by an earlier backtrack, or not a `thought`).
     - `final_answer_without_thought`: `final_answer` issued as the first step without any prior `thought`.
     - `unclosed_pending_calls` (end of trace, `step_id: null`): trace ends with unresolved `pending_calls`.
     - `missing_final_answer` (end of trace, `step_id: null`): `require_final_answer` is `true` and no `final_answer` was reached.

3. **Canonical call signatures, loop / oscillation detection, and error circuit breaker**:
   - `canonical_call_signature(tool, args)` returns `(tool, canonical_args_json)` using recursively sorted keys, integer normalization (`0.0` -> `0`, `1.0` -> `1`), and strict `bool` vs `int` separation (`true` != `1`), compact UTF-8 JSON.
   - Tool calls append to the global `call_history` in invocation order (not cleared by `backtrack`).
   - `repeat_loop`: emitted once per run when the trailing identical signature count equals `max_repeat`: `{"kind": "repeat_loop", "step_id": int, "tool": str, "args_json": str, "count": int}`.
   - `oscillation_loop`: checked for period `p = 2` then `p = 3` when trailing `p * max_oscillation_cycles` calls form an exact repeating pattern of length `p` with at least 2 distinct signatures (never firing on uniform `A, A, A, A`). Emitted once per continuous oscillation episode (deduplicated across cyclic rotations): `{"kind": "oscillation_loop", "step_id": int, "period": p, "cycles": int, "tools": list[str]}`.
   - `consecutive_errors`: increments on each `observation` with `status == "error"` and resets to `0` on `status == "ok"`. Emitted when count equals `max_consecutive_errors`: `{"kind": "consecutive_errors", "step_id": int, "count": int, "call_id": str}`.
   - `circuit_broken` is `true` iff `loop_alerts` is non-empty.

4. **Multi-level backtrack branch compression**:
   - When `valid_trace` is `false`, `compressed_steps` and `compression_stats` are `null`.
   - When `valid_trace` is `true`, replays steps on a live stack: on each `backtrack`, pops all steps after the anchor `thought` (counting them in `reverted_steps`) and drops the `backtrack` marker itself (counting it in `backtrack_markers`). Supports nested multi-level backtracks.
   - Renumbers surviving mainline steps sequentially `step_id: 1..M` while preserving `orig_step_id`, and reports `compression_stats`: `original_steps`, `effective_steps`, `reverted_steps`, `backtrack_markers`, `saved_steps` (`original_steps - effective_steps`), and `compression_ratio` (`round(saved_steps / original_steps, 6)`).

## Output Contract

```json
[{
  "name": "basic_trace",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "analyze",
      "valid_trace": true,
      "violations": [],
      "loop_alerts": [],
      "circuit_broken": false,
      "total_steps": 5,
      "tool_calls_count": 1,
      "compressed_steps": [{"step_id": 1, "orig_step_id": 1, "type": "thought", "content": "..."}],
      "compression_stats": {"original_steps": 5, "effective_steps": 5, "reverted_steps": 0, "backtrack_markers": 0, "saved_steps": 0, "compression_ratio": 0.0}
    }
  ]
}]
```

Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
