# agentdag

Zero-dependency Python 3.9 Agent DAG workflow orchestrator with static graph validation, conditional edge routing, AND/OR join skip propagation, controlled explicit loop edges, parallel write-conflict detection, reducers, and node retries.

## Layout

- `agentdag/__init__.py`, `agentdag/validator.py`, `agentdag/engine.py`: Exports `WorkflowError`, `validate_graph`, `eval_condition`, `execute_workflow`, `evaluate_case`.
- `dag_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_dag.json`, `strict_dag.json`); `tests/test_agentdag.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B dag_check.py fixtures/basic_dag.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails schema validation or file reading, `2` if no arguments are given.

Case object schema (violations raise `WorkflowError` -> `valid: false`, exit code `1`):
- `name` (optional non-empty `str`, defaults to file stem).
- `workflows` (non-empty `list[dict]`). Each workflow has:
  - `id`: unique non-empty `str` within the case.
  - `initial_state`: optional `dict` (default `{}`).
  - `max_steps`: optional positive `int` (not `bool`, `>= 1`, default `100`).
  - `entry_nodes`: optional `list[str]` (if omitted, defaults to all nodes with zero forward in-degree).
  - `nodes`: `list[dict]`. Each node requires:
    - `id`: non-empty `str`.
    - `join_policy`: optional `"all"` or `"any"` (default `"all"`).
    - `max_retries`: optional non-negative `int` (not `bool`, `>= 0`, default `0`).
    - `reducer`: optional `dict[str, str]` mapping state keys to one of `"sum"`, `"append"`, `"merge_dict"`, `"last_wins"`.
    - `writes`: optional `dict` (default `{}`; used when `attempts` is absent).
    - `attempts`: optional non-empty `list[dict]`, each with `ok` (`bool`), optional `writes` (`dict`), optional `error` (`str`). When present, each attempt consumes the next item (repeating the last item if exhausted).
  - `edges`: optional `list[dict]` (default `[]`). Each edge requires:
    - `from`: non-empty `str`, `to`: non-empty `str`.
    - `condition`: optional `null` or `{"field": non-empty str, "op": str, "value"?: any}` where `op` is one of `==`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `exists`. For `in`, `value` must be a `list`. For `exists`, `value` is optional `bool` (default `True`).
    - `loop`: optional `bool` (default `False`).
    - `max_iterations`: optional integer/value validated during static graph checks.

## Specification Rules

### 1. Static Graph Validation (`validate_graph`)
Checked before execution in this exact order. Any violation stops the workflow with `status: "invalid_graph"` and matching `error_code`:
1. `NO_ENTRY_NODE`: `nodes` is empty, or `entry_nodes` is explicitly provided as `[]`.
2. `DUPLICATE_NODE`: two nodes share the same `id`.
3. `UNKNOWN_NODE`: any edge `from`/`to` or any item in `entry_nodes` references a node not in `nodes`.
4. `DUPLICATE_EDGE`: two edges share the same `(from, to, loop)` tuple.
5. `INVALID_LOOP_CONFIG`: a `loop: true` edge omits `max_iterations` or provides a non-integer, `bool`, or `< 1` value; or a `loop: false` edge supplies a non-null `max_iterations`.
6. `ILLEGAL_CYCLE`: the forward graph (all edges with `loop: false`) contains any cycle (including a non-loop self-loop).

### 2. Conditional Edge Evaluation (`eval_condition`)
- `field` supports dotted lookup into nested dicts (e.g. `"meta.tier"`). If any intermediate segment is missing or not a `dict`, the field is considered absent.
- `exists`: returns `(present == expected)` where `expected` defaults to `True`. A key present with value `null`, `0`, or `false` counts as present.
- For `==`, `!=`, `>`, `>=`, `<`, `<=`, `in`: if `field` is absent from `state`, the condition evaluates to `False`.
- Strict type equality: `bool` is never equal to `int`/`float` (`True != 1`, `False != 0`) for `==`, `!=`, and `in` membership checks.
- Ordering (`>`, `>=`, `<`, `<=`): evaluates only when both sides are non-`bool` numbers (`int`/`float`) or both are `str`; otherwise returns `False`.

### 3. Round-Based Scheduling & AND/OR Skip Propagation
- Forward edges start as `"pending"`. When `entry_nodes` is provided, only those nodes start ready; other zero-in-degree nodes are marked `"skipped"` (and their forward outgoing edges `"inactive"`). Otherwise all zero-forward-in-degree nodes start ready.
- At the start of each round, run a skip/readiness resolution pass to a fixed point:
  - Any `"pending"` node with forward incoming edges whose incoming edges are all non-`"pending"` is resolved:
    - `join_policy == "all"` (AND join): ready iff **every** forward incoming edge is `"active"`; if **any** incoming edge is `"inactive"`, the node is marked `"skipped"` and all its forward outgoing edges become `"inactive"`.
    - `join_policy == "any"` (OR join): ready iff **at least one** forward incoming edge is `"active"`; only when **all** forward incoming edges are `"inactive"` is the node marked `"skipped"` (setting its forward outgoing edges to `"inactive"`).
- Newly skipped nodes in this round are collected in ascending `id` order.
- Ready nodes (newly ready forward nodes plus loop-activated targets) are sorted by ascending `id`.
- If no nodes are ready: if any nodes were newly skipped in this final pass, append a trace entry with `executed: []`, `skipped: [...]`; then finish with `status: "completed"`.
- If the round number would exceed `max_steps`, stop with `status: "failed"`, `error_code: "MAX_STEPS_EXCEEDED"`.

### 4. Retries, Parallel Write-Conflict Detection & Reducers
- Each ready node executes in ascending `id` order, trying up to `1 + max_retries` attempts. Cumulative attempts per node are recorded in `node_attempts` (sorted by `id`).
- If any ready node fails after exhausting `max_retries`, commit **no** writes from this round and terminate with `status: "failed"`, `error_code: "NODE_FAILED"`.
- Collect staged writes from all succeeded nodes in the round grouped by state key (ordered by ascending node `id`):
  - If 2 or more nodes write the same key `k`: every writer must declare the exact same reducer name for `k` in its `reducer` map. Otherwise commit **no** writes from this round and terminate with `status: "failed"`, `error_code: "WRITE_CONFLICT"` and `conflict_keys` set to the sorted list of conflicting keys.
  - Apply each key atomically on a copy of `state`:
    - `"sum"`: starts from `0` if absent; existing value and all written values must be non-`bool` `int`/`float`.
    - `"append"`: starts from `[]` if absent; existing value must be `list`; each written value is appended as a single element in ascending node `id` order.
    - `"merge_dict"`: starts from `{}` if absent; existing value and all written values must be `dict`; shallow-merged in ascending node `id` order.
    - `"last_wins"` or single writer with no reducer: overwrites with the last written value (in ascending node `id` order).
    - Any type mismatch aborts the round without mutating `state` and terminates with `status: "failed"`, `error_code: "REDUCER_TYPE_ERROR"`.

### 5. Controlled Explicit Loop Edges
- After committing round writes, evaluate outgoing edges of nodes executed in this round against the updated `state`:
  - Forward outgoing edges become `"active"` or `"inactive"`.
  - Loop edges (`loop: true`) with true condition check `loop_count[edge] + 1 <= max_iterations`. If exceeded, record this round's trace entry and terminate with `status: "failed"`, `error_code: "LOOP_LIMIT_EXCEEDED"`.
  - Otherwise increment `loop_count["from->to"]`, record `"from->to"` in `loop_triggered`, and add `edge["to"]` to next-round loop targets `T`.
- When `T` is non-empty, compute `R`: all nodes reachable from `T` in the forward graph (including `T`). Reset the status of every node in `R` to `"pending"` and reset every forward edge whose `from` is in `R` to `"pending"`. Nodes in `T` become directly ready in the next round without waiting on external incoming edges, while external edges into `R \ T` keep their existing states.

## Output Contract

```json
[{
  "name": "basic_dag",
  "valid": true,
  "error": null,
  "results": [
    {
      "id": "wf_linear",
      "status": "completed",
      "error_code": null,
      "error": null,
      "final_state": {"score": 90, "approved": true},
      "executed_order": ["fetch", "approve"],
      "skipped_nodes": [],
      "node_attempts": {"approve": 1, "fetch": 1},
      "loop_iterations": {},
      "conflict_keys": [],
      "trace": [
        {"round": 1, "executed": ["fetch"], "skipped": [], "retries": {"fetch": 0}, "loop_triggered": []},
        {"round": 2, "executed": ["approve"], "skipped": [], "retries": {"approve": 0}, "loop_triggered": []}
      ]
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
