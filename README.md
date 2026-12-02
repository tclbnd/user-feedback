# ssetool

Zero-dependency Python 3.9 **WHATWG HTML §9.2 Server-Sent Events (SSE)** stream parser, OpenAI-style **concurrent LLM Tool-Call** delta reassembler, and integer **token/cost attribution** engine.

## Layout

- `ssetool/__init__.py`, `ssetool/engine.py`: Exports `SseError`, `parse_sse_stream`, `reassemble_stream`, `evaluate_case`.
- `sse_reassemble.py`: CLI entry point.
- `fixtures/`: Sample JSON cases (`basic_chat.json`, `parallel_tools_stream.json`).
- `tests/test_ssetool.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B sse_reassemble.py fixtures/basic_chat.json [more_cases.json ...]
```

Prints a JSON array (in argument order) to `stdout`. Exits `0` if all cases succeed, `1` if any fails, `2` if no arguments are given.

Each JSON case object supports:
- `name` (optional `str`, defaults to file stem).
- `mode` (optional `"llm_stream"` | `"sse_only"`, default `"llm_stream"`).
- Stream payload (provide **exactly one**):
  - `chunks`: `list[str]` (each chunk UTF-8 encoded into raw bytes in order).
  - `chunks_b64`: `list[str]` (each chunk strict Base64-decoded into raw bytes in order, allowing arbitrary mid-character UTF-8 and mid-line splits).
- `require_done` (optional `bool`, default `true`, `llm_stream` only): require `data: [DONE]` sentinel before EOF.
- `event_filter` (optional non-empty `list[str]`, default `["message"]`, `llm_stream` only): dispatched SSE event types routed to the LLM frame reassembler; other event types are collected in `sse.passthrough_events`.
- `pricing` (optional object, `llm_stream` only): non-negative integer micro-USD per 1,000,000 tokens: `{"input_per_m": int, "output_per_m": int, "cached_input_per_m"?: int, "reasoning_per_m"?: int}` (defaults: `cached_input_per_m = input_per_m`, `reasoning_per_m = output_per_m`).

## Protocol & Reassembly Contract

- **WHATWG SSE (§9.2)**:
  - Incremental UTF-8 decode (`errors="replace"`); strip at most one leading UTF-8 BOM (`U+FEFF`) at stream start (subsequent BOMs remain intact).
  - Recognize `\r\n`, `\n`, and `\r` line endings across arbitrary chunk boundaries without splitting `\r\n`.
  - Lines starting with `:` are comments (counted in `comments_ignored`); lines without `:` treat the whole line as field name with empty value; lines with `:` split on the first `:` and strip at most one single leading U+0020 space from the value (preserving further spaces and `\t`).
  - Field names are case-sensitive: `data` appends value + `\n` to data buffer; `event` sets event type buffer; `id` updates last-event-ID buffer unless value contains `\x00` (NUL); `retry` updates `retry_ms` only when value is non-empty ASCII digits `0-9`.
  - Blank line commits `last_event_id` from buffer, dispatches an event if at least one `data` field occurred (joining values with `\n`, defaulting empty event type to `"message"`), and resets `data` and `event` buffers (retaining `last_event_id`). Unterminated trailing buffers at EOF are discarded without dispatching or updating `last_event_id`.
- **LLM Tool-Call Reassembly (`llm_stream`)**:
  - Parses JSON object frames in `event_filter` until exact `data == "[DONE]"`. Rejects malformed JSON, duplicate `[DONE]`, any dispatched event after `[DONE]`, missing `finish_reason`, duplicate `finish_reason`, deltas after `finish_reason`, conflicting `id`/`model`/`role`, or missing `[DONE]` when `require_done` is true.
  - Accepts standalone trailing `usage` frames with `choices: []` and ignores `"usage": null`. Rejects duplicate non-null `usage`.
  - Routes `choices[0].delta.tool_calls[]` by non-negative integer `index` (`0, 1, ..., k-1` contiguous at stream end). For each `index`, `id` and `function.name` are established on that slot's first chunk; later chunks may omit them (or pass `null`/`""`) and must not conflict. Concatenated `function.arguments` for each slot must parse via `json.loads` into a JSON object (`dict`). Rejects `finish_reason == "tool_calls"` with zero tool calls.
- **Usage & Attribution**:
  - `prompt_tokens` includes `prompt_tokens_details.cached_tokens` (`uncached_prompt_tokens = prompt_tokens - cached_tokens`); `completion_tokens` includes `completion_tokens_details.reasoning_tokens` (`visible_completion_tokens = completion_tokens - reasoning_tokens`); `total_tokens` (if present) must equal `prompt_tokens + completion_tokens`.
  - Allocates `visible_completion_tokens` across fixed items `["content", "tool_call:0", ...]` proportionally to UTF-8 byte lengths (`content` bytes; `name` + `arguments_raw` bytes per tool call) using integer Largest Remainder (Hamilton) method, breaking remainder ties in item order (`content` first, then `tool_call` ascending). If total visible output bytes is `0`, `unattributed_output_tokens = visible_completion_tokens`.
  - Exact integer pico-USD: `uncached_prompt_tokens * input_per_m + cached_tokens * cached_input_per_m + visible_completion_tokens * output_per_m + reasoning_tokens * reasoning_per_m`, rounded half-up to micro-USD via `(pico + 500_000) // 1_000_000`.

## Output Contract

`llm_stream` success:
```json
[{
  "name": "basic_chat", "mode": "llm_stream", "valid": true, "error": null,
  "sse": {"event_count": 4, "comments_ignored": 0, "last_event_id": "", "retry_ms": null, "passthrough_events": []},
  "events": null,
  "message": {
    "response_id": "chatcmpl-01", "model": "gpt-4o-mini", "role": "assistant",
    "content": "Checking weather.", "finish_reason": "tool_calls", "done": true,
    "tool_calls": [{"index": 0, "id": "call_weather_1", "type": "function", "name": "get_weather", "arguments_raw": "{\"city\":\"Tokyo\"}", "arguments": {"city": "Tokyo"}, "chunk_count": 2}]
  },
  "usage": {"prompt_tokens": 120, "uncached_prompt_tokens": 120, "cached_tokens": 0, "completion_tokens": 44, "visible_completion_tokens": 44, "reasoning_tokens": 0, "total_tokens": 164},
  "attribution": {
    "visible_output_bytes": 44, "unattributed_output_tokens": 0,
    "items": [{"target": "content", "utf8_bytes": 17, "attributed_tokens": 17}, {"target": "tool_call:0", "tool_call_id": "call_weather_1", "name": "get_weather", "utf8_bytes": 27, "attributed_tokens": 27}],
    "cost_pico_usd": 74000000, "cost_micro_usd": 74
  }
}]
```

`sse_only` success: `events` contains `[{"event", "data", "id"}, ...]`, while `message`, `usage`, and `attribution` are `null`.
Invalid case: `{"name": "...", "mode": "...", "valid": false, "error": "<message>", "sse": null, "events": null, "message": null, "usage": null, "attribution": null}`.
