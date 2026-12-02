"""WHATWG HTML §9.2 SSE parser, concurrent LLM tool-call reassembler, and
integer token/cost attribution engine (zero-dependency, Python 3.9+)."""
import base64
import binascii
import codecs
import json


class SseError(ValueError):
    """Raised on stream parsing or reassembly errors."""


def _decode_chunks(case):
    """Return the raw byte chunks for a case, requiring exactly one payload."""
    if not isinstance(case, dict):
        raise SseError("case must be a JSON object")
    has_chunks = case.get("chunks") is not None
    has_b64 = case.get("chunks_b64") is not None
    if has_chunks and has_b64:
        raise SseError("provide exactly one of 'chunks' or 'chunks_b64', not both")
    if has_chunks:
        out = []
        for i, c in enumerate(case["chunks"]):
            if not isinstance(c, str):
                raise SseError(f"chunks[{i}] must be a string")
            out.append(c.encode("utf-8"))
        return out
    if has_b64:
        out = []
        for i, c in enumerate(case["chunks_b64"]):
            if not isinstance(c, str):
                raise SseError(f"chunks_b64[{i}] must be a string")
            try:
                out.append(base64.b64decode(c, validate=True))
            except (binascii.Error, ValueError) as exc:
                raise SseError(f"invalid base64 in chunks_b64[{i}]: {exc}") from exc
        return out
    raise SseError("missing stream chunks: provide 'chunks' or 'chunks_b64'")


def _split_lines(text):
    """Split text on CRLF / LF / CR line terminators (WHATWG §9.2.6).

    Returns the list of terminated lines; any unterminated trailing partial
    line at EOF is discarded (its fields never take effect).
    """
    lines = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            lines.append(text[start:i])
            i += 1
            start = i
        elif c == "\r":
            lines.append(text[start:i])
            i += 1
            if i < n and text[i] == "\n":
                i += 1
            start = i
        else:
            i += 1
    return lines


def parse_sse_stream(raw_chunks):
    """Parse raw byte chunks into SSE events per WHATWG HTML §9.2.

    Incrementally decodes UTF-8 with U+FFFD replacement (arbitrary chunk
    splits are safe), strips at most one leading BOM, and honors CR/LF/CRLF
    line endings, comments, multi-line data, id/retry field rules, and EOF
    discard of unterminated buffers.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    parts = []
    for i, chunk in enumerate(raw_chunks):
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise SseError(f"raw chunk {i} must be bytes")
        parts.append(decoder.decode(bytes(chunk)))
    parts.append(decoder.decode(b"", final=True))
    text = "".join(parts)
    if text.startswith("﻿"):
        text = text[1:]

    events = []
    data_buf = []
    event_buf = ""
    id_buf = ""
    last_event_id = ""
    retry_ms = None
    comments_ignored = 0

    for line in _split_lines(text):
        if line == "":
            # Blank line: commit last-event-ID, dispatch if any data was seen,
            # then reset the data and event-type buffers.
            last_event_id = id_buf
            if data_buf:
                events.append({
                    "event": event_buf if event_buf else "message",
                    "data": "\n".join(data_buf),
                    "id": last_event_id,
                })
            data_buf = []
            event_buf = ""
            continue
        if line.startswith(":"):
            comments_ignored += 1
            continue
        if ":" in line:
            field, value = line.split(":", 1)
            if value.startswith(" "):
                value = value[1:]
        else:
            field, value = line, ""
        if field == "data":
            data_buf.append(value)
        elif field == "event":
            event_buf = value
        elif field == "id":
            if "\x00" not in value:
                id_buf = value
        elif field == "retry":
            if value and all("0" <= ch <= "9" for ch in value):
                retry_ms = int(value)
        # Unknown field names are ignored (case-sensitive matching).

    # EOF: unterminated data/event/id buffers are discarded without
    # dispatching and without updating last_event_id.
    return {
        "events": events,
        "event_count": len(events),
        "comments_ignored": comments_ignored,
        "last_event_id": last_event_id,
        "retry_ms": retry_ms,
    }


def _parse_usage(raw):
    if not isinstance(raw, dict):
        raise SseError("usage frame must be a JSON object")

    def _int(field, value):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise SseError(f"usage.{field} must be a non-negative integer")
        return value

    prompt = _int("prompt_tokens", raw.get("prompt_tokens", 0))
    completion = _int("completion_tokens", raw.get("completion_tokens", 0))
    ptd = raw.get("prompt_tokens_details") or {}
    ctd = raw.get("completion_tokens_details") or {}
    if not isinstance(ptd, dict) or not isinstance(ctd, dict):
        raise SseError("usage token details must be JSON objects")
    cached = _int("prompt_tokens_details.cached_tokens", ptd.get("cached_tokens", 0))
    reasoning = _int("completion_tokens_details.reasoning_tokens", ctd.get("reasoning_tokens", 0))
    if cached > prompt:
        raise SseError("cached_tokens exceeds prompt_tokens")
    if reasoning > completion:
        raise SseError("reasoning_tokens exceeds completion_tokens")
    total = raw.get("total_tokens")
    if total is not None:
        total = _int("total_tokens", total)
        if total != prompt + completion:
            raise SseError(
                f"total_tokens {total} != prompt_tokens + completion_tokens ({prompt + completion})"
            )
    return {
        "prompt_tokens": prompt,
        "uncached_prompt_tokens": prompt - cached,
        "cached_tokens": cached,
        "completion_tokens": completion,
        "visible_completion_tokens": completion - reasoning,
        "reasoning_tokens": reasoning,
        "total_tokens": total if total is not None else prompt + completion,
    }


def reassemble_stream(raw_chunks, require_done=True, event_filter=None, pricing=None):
    """Reassemble an OpenAI-style streaming tool-call response from SSE."""
    sse = parse_sse_stream(raw_chunks)
    filter_set = set(event_filter) if event_filter is not None else {"message"}
    if not filter_set:
        raise SseError("event_filter must be a non-empty list")

    passthrough = []
    done_seen = False

    response_id = None
    model = None
    role = None
    content_parts = []
    finish_reason = None
    usage = None
    slots = {}

    for ev in sse["events"]:
        if ev["event"] not in filter_set:
            if done_seen:
                raise SseError("event received after [DONE] sentinel")
            passthrough.append(ev)
            continue
        if ev["data"] == "[DONE]":
            if done_seen:
                raise SseError("duplicate [DONE] sentinel")
            done_seen = True
            continue
        if done_seen:
            raise SseError("event received after [DONE] sentinel")

        try:
            frame = json.loads(ev["data"])
        except ValueError as exc:
            raise SseError(f"invalid json frame: {exc}") from exc
        if not isinstance(frame, dict):
            raise SseError("frame must be a JSON object")

        fid = frame.get("id")
        if fid is not None:
            if response_id is None:
                response_id = fid
            elif fid != response_id:
                raise SseError(f"conflicting response id: {fid!r} != {response_id!r}")
        fmodel = frame.get("model")
        if fmodel is not None:
            if model is None:
                model = fmodel
            elif fmodel != model:
                raise SseError(f"conflicting model: {fmodel!r} != {model!r}")

        if frame.get("usage") is not None:
            if usage is not None:
                raise SseError("duplicate non-null usage frame")
            usage = _parse_usage(frame["usage"])

        choices = frame.get("choices") or []
        if not isinstance(choices, list):
            raise SseError("choices must be a list")
        if not choices:
            continue
        if finish_reason is not None:
            raise SseError("delta received after finish_reason")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise SseError("choice must be a JSON object")
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            raise SseError("delta must be a JSON object")

        drole = delta.get("role")
        if drole is not None:
            if role is None:
                role = drole
            elif drole != role:
                raise SseError(f"conflicting role: {drole!r} != {role!r}")
        dcontent = delta.get("content")
        if dcontent is not None:
            if not isinstance(dcontent, str):
                raise SseError("content delta must be a string")
            content_parts.append(dcontent)

        tool_calls = delta.get("tool_calls") or []
        if not isinstance(tool_calls, list):
            raise SseError("tool_calls must be a list")
        for tc in tool_calls:
            if not isinstance(tc, dict):
                raise SseError("tool_call chunk must be a JSON object")
            idx = tc.get("index")
            if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0:
                raise SseError(f"tool_call index must be a non-negative integer, got {idx!r}")
            slot = slots.get(idx)
            if slot is None:
                slot = {
                    "index": idx, "id": "", "type": "function", "name": "",
                    "arguments_parts": [], "chunk_count": 0,
                }
                slots[idx] = slot
            slot["chunk_count"] += 1
            tc_id = tc.get("id")
            if tc_id:
                if slot["id"] and tc_id != slot["id"]:
                    raise SseError(f"conflicting tool_call id on index {idx}: {tc_id!r}")
                slot["id"] = tc_id
            tc_type = tc.get("type")
            if tc_type:
                slot["type"] = tc_type
            fn = tc.get("function") or {}
            if not isinstance(fn, dict):
                raise SseError("tool_call.function must be a JSON object")
            fn_name = fn.get("name")
            if fn_name:
                if slot["name"] and fn_name != slot["name"]:
                    raise SseError(f"conflicting tool_call name on index {idx}: {fn_name!r}")
                slot["name"] = fn_name
            fn_args = fn.get("arguments")
            if fn_args is not None:
                if not isinstance(fn_args, str):
                    raise SseError("tool_call arguments delta must be a string")
                slot["arguments_parts"].append(fn_args)

        fr = choice.get("finish_reason")
        if fr is not None:
            finish_reason = fr

    if require_done and not done_seen:
        raise SseError("stream ended without [DONE] sentinel")
    if finish_reason is None:
        raise SseError("missing finish_reason")

    indices = sorted(slots)
    if indices != list(range(len(indices))):
        raise SseError(f"tool_call indices must be contiguous 0..k-1, got {indices}")
    if finish_reason == "tool_calls" and not slots:
        raise SseError('finish_reason "tool_calls" with zero tool calls')

    assembled_tools = []
    for idx in indices:
        slot = slots[idx]
        raw_args = "".join(slot["arguments_parts"])
        try:
            parsed_args = json.loads(raw_args)
        except ValueError as exc:
            raise SseError(f"invalid tool arguments on index {idx}: {exc}") from exc
        if not isinstance(parsed_args, dict):
            raise SseError(f"tool arguments on index {idx} must parse to a JSON object")
        assembled_tools.append({
            "index": idx,
            "id": slot["id"],
            "type": slot["type"],
            "name": slot["name"],
            "arguments_raw": raw_args,
            "arguments": parsed_args,
            "chunk_count": slot["chunk_count"],
        })

    content = "".join(content_parts)
    attribution = None
    if usage is not None:
        items = [{"target": "content", "utf8_bytes": len(content.encode("utf-8"))}]
        for tc in assembled_tools:
            items.append({
                "target": f"tool_call:{tc['index']}",
                "tool_call_id": tc["id"],
                "name": tc["name"],
                "utf8_bytes": len(tc["name"].encode("utf-8")) + len(tc["arguments_raw"].encode("utf-8")),
            })
        total_bytes = sum(it["utf8_bytes"] for it in items)
        vis = usage["visible_completion_tokens"]
        if total_bytes == 0:
            unattributed = vis
            for it in items:
                it["attributed_tokens"] = 0
        else:
            unattributed = 0
            floors = [vis * it["utf8_bytes"] // total_bytes for it in items]
            remainders = [vis * it["utf8_bytes"] - f * total_bytes for it, f in zip(items, floors)]
            leftover = vis - sum(floors)
            # Largest remainder (Hamilton); ties break in item order.
            order = sorted(range(len(items)), key=lambda i: (-remainders[i], i))
            for i in order[:leftover]:
                floors[i] += 1
            for it, f in zip(items, floors):
                it["attributed_tokens"] = f
        cost_pico = None
        cost_micro = None
        if pricing is not None:
            input_per_m = pricing["input_per_m"]
            output_per_m = pricing["output_per_m"]
            cached_per_m = pricing.get("cached_input_per_m", input_per_m)
            reasoning_per_m = pricing.get("reasoning_per_m", output_per_m)
            cost_pico = (
                usage["uncached_prompt_tokens"] * input_per_m
                + usage["cached_tokens"] * cached_per_m
                + usage["visible_completion_tokens"] * output_per_m
                + usage["reasoning_tokens"] * reasoning_per_m
            )
            cost_micro = (cost_pico + 500_000) // 1_000_000
        attribution = {
            "visible_output_bytes": total_bytes,
            "unattributed_output_tokens": unattributed,
            "items": items,
            "cost_pico_usd": cost_pico,
            "cost_micro_usd": cost_micro,
        }

    return {
        "sse": {
            "event_count": sse["event_count"],
            "comments_ignored": sse["comments_ignored"],
            "last_event_id": sse["last_event_id"],
            "retry_ms": sse["retry_ms"],
            "passthrough_events": passthrough,
        },
        "message": {
            "response_id": response_id,
            "model": model,
            "role": role if role is not None else "assistant",
            "content": content,
            "finish_reason": finish_reason,
            "done": done_seen,
            "tool_calls": assembled_tools,
        },
        "usage": usage,
        "attribution": attribution,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    mode = case.get("mode", "llm_stream") if isinstance(case, dict) and isinstance(case.get("mode", "llm_stream"), str) else "llm_stream"
    try:
        raw_chunks = _decode_chunks(case)
        if mode == "sse_only":
            sse = parse_sse_stream(raw_chunks)
            return {
                "name": name, "mode": "sse_only", "valid": True, "error": None,
                "sse": {
                    "event_count": sse["event_count"],
                    "comments_ignored": sse["comments_ignored"],
                    "last_event_id": sse["last_event_id"],
                    "retry_ms": sse["retry_ms"],
                    "passthrough_events": [],
                },
                "events": sse["events"], "message": None, "usage": None, "attribution": None,
            }
        event_filter = case.get("event_filter")
        if event_filter is not None:
            if (
                not isinstance(event_filter, list)
                or not event_filter
                or not all(isinstance(e, str) for e in event_filter)
            ):
                raise SseError("event_filter must be a non-empty list of strings")
        pricing = case.get("pricing")
        if pricing is not None:
            if not isinstance(pricing, dict):
                raise SseError("pricing must be an object")
            if "input_per_m" not in pricing or "output_per_m" not in pricing:
                raise SseError("pricing requires input_per_m and output_per_m")
            for key in ("input_per_m", "output_per_m", "cached_input_per_m", "reasoning_per_m"):
                if key in pricing and (
                    not isinstance(pricing[key], int)
                    or isinstance(pricing[key], bool)
                    or pricing[key] < 0
                ):
                    raise SseError(f"pricing.{key} must be a non-negative integer")
        res = reassemble_stream(
            raw_chunks,
            require_done=bool(case.get("require_done", True)),
            event_filter=event_filter,
            pricing=pricing,
        )
        return {
            "name": name, "mode": "llm_stream", "valid": True, "error": None,
            "sse": res["sse"], "events": None,
            "message": res["message"], "usage": res["usage"], "attribution": res["attribution"],
        }
    except SseError as exc:
        return {
            "name": name, "mode": mode, "valid": False, "error": str(exc),
            "sse": None, "events": None, "message": None, "usage": None, "attribution": None,
        }
