# ctxtrim

Zero-dependency Python 3.9 LLM conversation context window budget estimator, message validator, consecutive-message merger, and atomic tool-call trimmer.

## Layout

- `ctxtrim/__init__.py`, `ctxtrim/tokens.py`, `ctxtrim/trimmer.py`: Exports `ContextTrimError`, `estimate_text_tokens`, `estimate_part_tokens`, `estimate_message_tokens`, `validate_messages`, `merge_consecutive_messages`, `group_atomic_blocks`, `trim_conversation`, `evaluate_case`.
- `ctxtrim_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_context.json`, `strict_context.json`); `tests/test_ctxtrim.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B ctxtrim_check.py fixtures/basic_context.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `estimate`: `{"op": "estimate", "messages": list[dict], "config"?: dict}` — validates schema and tool-call chains, computes deterministic per-message and total token counts plus atomic block count without merging or trimming.
  - `trim`: `{"op": "trim", "messages": list[dict], "config": dict}` — validates schema and tool-call chains, pins system/developer messages, optionally merges consecutive plain-text messages, builds indivisible atomic blocks, and trims to fit the effective input budget.

## Config Contract

All integer options reject booleans and floats:
- `max_tokens` (required for `trim`, optional for `estimate`): integer `>= 1`.
- `reserve_output_tokens` (optional, default `0`): integer `>= 0`. For `trim`, `available_budget = max_tokens - reserve_output_tokens` must be `>= 0` (otherwise raise `ContextTrimError`).
- `strategy` (optional, default `"fifo"`): `"fifo"` or `"keep_first_user"`.
- `merge_consecutive` (optional, default `false`): strict `bool`.
- `merge_separator` (optional, default `"\n\n"`): `str`.
- `message_overhead` (optional, default `4`): integer `>= 0`, per-message base overhead tokens.
- `reply_priming_tokens` (optional, default `3`): integer `>= 0`, conversation-level priming tokens added once to every conversation total.
- `image_low_tokens` (optional, default `85`): integer `>= 1`, token cost per `image_url` part with `detail == "low"`.
- `image_high_tokens` (optional, default `255`): integer `>= 1`, token cost per `image_url` part with `detail` in `("high", "auto")` (default `"high"`).

## Message Schema & Atomic Tool-Call Rules

- `messages` must be a `list` of `dict` objects (empty list `[]` is allowed).
- `id` (optional `str`): non-empty string unique within the operation; if omitted, defaults to `"m0"`, `"m1"`, ... by 0-based input index (still checked for uniqueness against explicit IDs).
- `role` (required `str`): one of `"system"`, `"developer"`, `"user"`, `"assistant"`, `"tool"`.
- `name` (optional `str` or `null`): if provided and not `null`, must be a non-empty `str`.
- `content`:
  - For `"system"`, `"developer"`, and `"tool"`: must be a `str` (no `null`, no multimodal block list).
  - For `"user"`: must be a `str` or non-empty `list` of content parts.
  - For `"assistant"`: if `tool_calls` is absent/empty, must be a `str` or non-empty `list` of content parts; if `tool_calls` is non-empty, may be `null`, `str`, or non-empty `list` of content parts.
  - Each multimodal content part must be a `dict`:
    - `{"type": "text", "text": str}`
    - `{"type": "image_url", "image_url": {"url": non_empty_str, "detail"?: "low" | "high" | "auto"}}` (omitted `detail` defaults to `"high"`; `"auto"` is billed as `"high"`).
- `tool_calls` (only allowed when `role == "assistant"`): optional `list[dict]`. When non-empty, each item requires non-empty `id` (`str`, globally unique across all `tool_calls` in the operation), non-empty `name` (`str`), and `arguments` (`str`).
- `tool_call_id` (required non-empty `str` when `role == "tool"`; forbidden on all other roles).
- **Atomic tool-call chain integrity**: Every `assistant` message with non-empty `tool_calls` MUST be immediately followed by the exact set of corresponding `tool` result messages (one per `tool_call.id`, in any order, with no duplicates, no missing IDs, and no intervening `user`, `assistant`, `system`, or `developer` messages). Any orphan `tool` message, unknown/duplicate `tool_call_id`, missing `tool` response, or interleaved message raises `ContextTrimError`.

## Deterministic Token Formula

- `estimate_text_tokens(text)`: `0` if `text == ""` else `(len(text.encode("utf-8")) + 3) // 4`.
- Multimodal part: `"text"` -> `estimate_text_tokens(part["text"])`; `"image_url"` -> `image_low_tokens` when `detail == "low"`, else `image_high_tokens`.
- `name` overhead: `1 + estimate_text_tokens(name)` if `name` is present else `0`.
- Each item in `tool_calls`: `6 + estimate_text_tokens(tc["name"]) + estimate_text_tokens(tc["arguments"])`.
- `tool` role metadata overhead: `2 + estimate_text_tokens(msg["tool_call_id"])`.
- Per-message total: `message_overhead + name_tokens + content_tokens + tool_calls_tokens + tool_id_tokens`.
- Conversation total: `sum(message_tokens) + reply_priming_tokens`.

## Pinning, Merging & Trimming Pipeline

1. **Pinning**: All messages with `role in ("system", "developer")` are extracted in original relative order and pinned at the top of the conversation (never trimmed). If `sum(pinned_tokens) + reply_priming_tokens > available_budget`, raise `ContextTrimError`.
2. **Consecutive Merging (`merge_consecutive == true`)**: Applied to the remaining non-pinned message sequence before atomic grouping. Two adjacent messages are merged iff:
   - Both have the same `role` in `("user", "assistant")` (never merge `system`, `developer`, or `tool`),
   - Neither has non-empty `tool_calls`,
   - Both have plain `str` `content` (multimodal `list` messages are never merged),
   - Both have identical `name` (`None == None` or equal strings).
   Merged chains keep the first message's `id`, join contents with `merge_separator`, recompute tokens for the merged message, and record the list of combined original IDs in `merged_groups` (only groups of length `>= 2`).
3. **Atomic Grouping**: Each `assistant` message with non-empty `tool_calls` together with all of its immediately following matching `tool` messages forms one indivisible atomic block (`kind == "tool_group"`). Every other non-pinned message is a single-message block (`kind == "message"`).
4. **Trimming**: While `pinned_tokens + sum(kept_block_tokens) + reply_priming_tokens > available_budget`:
   - `strategy == "fifo"`: drop the oldest remaining block (`index 0`).
   - `strategy == "keep_first_user"`: protect the first `user` block (lowest index block with a `user` message). Drop the oldest remaining block other than that protected first `user` block; only if no other non-pinned blocks remain and the budget is still exceeded, drop the protected first `user` block as well.
   Dropped blocks emit all member message IDs in original block order into `dropped_message_ids`.

## Output Contract

```json
[{
  "name": "basic_context",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "trim",
      "max_tokens": 60,
      "reserve_output_tokens": 0,
      "available_budget": 60,
      "strategy": "fifo",
      "input_message_count": 4,
      "post_merge_message_count": 4,
      "kept_message_count": 3,
      "dropped_message_count": 1,
      "dropped_block_count": 1,
      "dropped_message_ids": ["u1"],
      "merged_groups": [],
      "pinned_tokens": 10,
      "total_tokens": 35,
      "first_user_preserved": false,
      "messages": [
        {"id": "sys1", "role": "system", "content": "You help.", "tokens": 10, "pinned": true}
      ]
    }
  ]
}]
```

- `first_user_preserved` is `bool` when at least one `user` message exists in the input, or `null` if the input has no `user` messages.
- Each message item in `results[*].messages` includes `id`, `role`, `content`, `tokens`, `pinned`, plus `name` (when set), `tool_calls` (when non-empty), and `tool_call_id` (when `role == "tool"`).
- `estimate` outputs `{"op": "estimate", "message_count": int, "reply_priming_tokens": int, "total_tokens": int, "atomic_block_count": int, "messages": [...]}`.
- Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
