# streammux

Zero-dependency Python 3.9 concurrent multi-stream agent event multiplexer with per-stream ordered reassembly, idempotent deduplication, terminal sealing, clock-driven timeout reaping, and priority-aware backpressure scheduling.

## Layout

- `streammux/__init__.py`, `streammux/queue.py`, `streammux/engine.py`: Exports `MuxSchemaError`, `DEFAULT_PRIORITIES`, `PRIORITY_RANK`, `TERMINAL_KINDS`, `PriorityOutputQueue`, `StreamMultiplexer`, `evaluate_case`.
- `mux_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_stream.json`, `strict_stream.json`); `tests/test_streammux.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B mux_check.py fixtures/basic_stream.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `config` (optional `dict`):
  - `max_reorder_buffer`: strict `int >= 1` (default `8`).
  - `gap_timeout_ms`: strict `int >= 1` (default `5000`).
  - `idle_timeout_ms`: strict `int >= 1` (default `15000`).
  - `queue_capacity`: strict `int >= 1` (default `16`).
- `actions` (non-empty `list`):
  - `ingest`: `{"op": "ingest", "now_ms": int, "event": Event}`.
  - `tick`: `{"op": "tick", "now_ms": int}`.
  - `drain`: `{"op": "drain", "max_items"?: int}` (if omitted, drains all queued items; if provided, must be strict `int >= 1`).
  - `snapshot`: `{"op": "snapshot"}`.

All timestamps `now_ms` must be non-negative strict integers (`>= 0`, not `bool`) and monotonically non-decreasing (`now_ms >= clock_ms`, where `clock_ms` starts at `0`). Any invalid config, clock regression, malformed event, missing/empty `actions`, or unknown `op` returns `valid: false` with exit code `1`.

## Event Model & Stream Protocol

- **Structured JSON Event**:
  - `run_id` (non-empty `str`), `event_id` (non-empty `str`), `kind` in `{"delta", "telemetry", "tool_call", "tool_result", "heartbeat", "completed", "failed", "canceled"}`.
  - `seq`: for `kind == "heartbeat"`, `seq` must be omitted or `null`; for all other kinds, `seq` must be a non-negative strict integer (`>= 0`, not `bool`).
  - `priority` (optional): one of `"low"`, `"normal"`, `"high"`, `"critical"`. Defaults by `kind`: `"telemetry" -> "low"`, `"delta"|"tool_call"|"heartbeat" -> "normal"`, `"tool_result" -> "high"`, `"completed"|"failed"|"canceled" -> "critical"`. Priority ranks: `low=0 < normal=1 < high=2 < critical=3`.
  - `payload` (optional `dict`, default `{}`).
  - Terminal kinds: `TERMINAL_KINDS = {"completed", "failed", "canceled"}`.
- **Per-Stream Isolation & Ordered Reassembly**:
  - Each `run_id` starts in state `"active"` with `next_seq = 0`, empty reorder buffer, `gap_since_ms = null`, and `last_activity_ms = now_ms`.
  - `seen_event_ids` records every accepted, buffered, or heartbeat `event_id` seen on that stream.
  - **Idempotent Deduplication**: If `event_id` is already in `seen_event_ids` (whether active or sealed), drop silently with `outcome: "duplicate"`, increment `duplicates_dropped`, do not re-emit, and do not refresh `last_activity_ms`.
  - **Sealed Stream Rejection**: If the stream is not `"active"` (`"closed"`, `"gap_aborted"`, `"idle_reaped"`, `"buffer_overflow"`) and `event_id` is new, reject with `outcome: "post_terminal_rejected"` and increment `post_terminal_rejected`.
  - **Heartbeat (`kind == "heartbeat"`)**: On an active stream, records `event_id` in `seen_event_ids`, refreshes `last_activity_ms = now_ms`, returns `outcome: "heartbeat"`, and does not touch `next_seq`, reorder buffer, or output queue.
  - **Sequence Conflict**: On an active stream, if a new `event_id` arrives with `seq < next_seq` or `seq` already present in the reorder buffer, reject with `outcome: "seq_conflict"` and increment `seq_conflicts` (do not add to `seen_event_ids`).
  - **Out-of-Order Buffering & Overflow Protection**: If `seq > next_seq`, record `event_id` in `seen_event_ids` only if capacity allows: if `len(buffer) >= max_reorder_buffer`, do NOT buffer the event, transition stream status to `"buffer_overflow"`, clear `buffer` and `gap_since_ms`, increment `buffer_overflows`, and return `outcome: "buffer_overflow"`. Otherwise store in `buffer[seq]`, record `event_id`, refresh `last_activity_ms = now_ms`, set `gap_since_ms = now_ms` if it was `null`, and return `outcome: "buffered"`.
  - **In-Order Delivery & Contiguous Flush**: When `seq == next_seq`, record `event_id`, refresh `last_activity_ms = now_ms`, deliver `event`, and flush consecutive `next_seq` entries from `buffer` in strictly ascending `seq` order. Each delivered event increments `delivered_total`, appends to `emitted`, and is submitted to the global output queue.
  - **Terminal Sealing & Post-Terminal Buffer Cleanup**: Immediately upon delivering a terminal event (`completed`/`failed`/`canceled`), transition stream status to `"closed"`, set `terminal_kind = event.kind`, discard any higher-`seq` events still sitting in `buffer` (counting each discarded item in both `post_terminal_discarded` and global `post_terminal_rejected`), clear `buffer` and `gap_since_ms`, and stop flushing.
  - **Gap Timer Reset**: After a non-terminal flush completes on an `"active"` stream, set `gap_since_ms = null` if `buffer` is empty; if `buffer` still holds higher-`seq` events (a new gap remains), reset `gap_since_ms = now_ms`.
- **Clock-Driven `tick(now_ms)` Timeouts**:
  - Advances `clock_ms = now_ms` and inspects all `"active"` streams in ascending `run_id` order:
    - If `gap_since_ms is not None` and `now_ms - gap_since_ms >= gap_timeout_ms`: set status `"gap_aborted"`, clear `buffer` and `gap_since_ms`, increment `gap_aborts`, append `run_id` to `gap_aborted`.
    - Else if `now_ms - last_activity_ms >= idle_timeout_ms`: set status `"idle_reaped"`, clear `buffer` and `gap_since_ms`, increment `idle_reaps`, append `run_id` to `idle_reaped`.
- **Global Output Queue Backpressure (`queue_capacity`)**:
  - When `len(queue) < queue_capacity`: append event to tail and increment `enqueued_total`.
  - When `len(queue) == queue_capacity`: search queued items whose priority rank is strictly lower than the incoming event's priority rank (`item.rank < incoming.rank`).
    - If one or more exist: evict the item with the **lowest** priority rank (breaking ties by oldest FIFO position), append the incoming event to the tail, increment `enqueued_total`, `backpressure_dropped`, and `dropped_by_priority[evicted.priority]`, and record the evicted item summary in `backpressure_evicted`.
    - Otherwise (all queued items have priority `>= incoming`): drop the incoming event itself, increment `backpressure_dropped` and `dropped_by_priority[incoming.priority]`, and record the incoming item summary in `backpressure_dropped_self`.

## Output Contract

```json
[{
  "name": "basic_stream",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "ingest", "run_id": "r1", "event_id": "e1", "outcome": "delivered",
      "emitted": [{"run_id": "r1", "seq": 0, "event_id": "e1", "kind": "delta", "priority": "normal", "payload": {"text": "hi"}}],
      "backpressure_evicted": [], "backpressure_dropped_self": [], "post_terminal_discarded": 0,
      "stream_status": "active"
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
