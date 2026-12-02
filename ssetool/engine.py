"""Basic line-oriented SSE parser and single-slot stream accumulator prototype."""
import base64
import json


class SseError(ValueError):
    """Raised on stream parsing or reassembly errors."""


def _decode_chunks(case):
    if "chunks" in case and case["chunks"] is not None:
        return [c.encode("utf-8") for c in case["chunks"]]
    if "chunks_b64" in case and case["chunks_b64"] is not None:
        return [base64.b64decode(c) for c in case["chunks_b64"]]
    raise SseError("missing stream chunks")


def parse_sse_stream(raw_chunks):
    """Split decoded chunks on LF and group simple SSE fields into events."""
    parts = []
    for chunk in raw_chunks:
        try:
            parts.append(chunk.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise SseError(f"decode error: {exc}") from exc
    text = "".join(parts)

    events = []
    data_lines = []
    event_type = "message"
    last_id = ""
    retry_ms = None
    comments_ignored = 0

    for raw_line in text.split("\n"):
        line = raw_line.rstrip("\r")
        if line == "":
            payload = "\n".join(data_lines)
            if payload:
                events.append({"event": event_type, "data": payload, "id": last_id})
                data_lines = []
                event_type = "message"
            continue
        if line.startswith(":"):
            comments_ignored += 1
            continue
        if ":" not in line:
            continue
        field, value = line.split(":", 1)
        value = value.strip()
        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event_type = value or "message"
        elif field == "id":
            last_id = value
        elif field == "retry":
            if value.isdigit():
                retry_ms = int(value)

    if data_lines:
        payload = "\n".join(data_lines)
        if payload:
            events.append({"event": event_type, "data": payload, "id": last_id})

    return {
        "events": events,
        "event_count": len(events),
        "comments_ignored": comments_ignored,
        "last_event_id": last_id,
        "retry_ms": retry_ms,
    }


def reassemble_stream(raw_chunks, require_done=True, event_filter=None, pricing=None):
    """Assemble simple single-stream text and sequential tool_call deltas."""
    sse = parse_sse_stream(raw_chunks)
    filter_set = set(event_filter or ["message"])
    passthrough = []
    done_seen = False

    response_id = None
    model = None
    role = "assistant"
    content_parts = []
    finish_reason = None
    usage = None
    active_tool = None
    tools = []

    for ev in sse["events"]:
        if ev["event"] not in filter_set:
            passthrough.append(ev)
            continue
        if ev["data"] == "[DONE]":
            done_seen = True
            break
        try:
            frame = json.loads(ev["data"])
        except Exception as exc:
            raise SseError(f"invalid json frame: {exc}") from exc

        if frame.get("id"):
            response_id = frame["id"]
        if frame.get("model"):
            model = frame["model"]

        choices = frame.get("choices") or []
        if not choices:
            continue

        choice = choices[0]
        delta = choice.get("delta") or {}
        if delta.get("role"):
            role = delta["role"]
        if delta.get("content") is not None:
            content_parts.append(delta["content"])
        if delta.get("tool_calls"):
            for tc in delta["tool_calls"]:
                fn = tc.get("function") or {}
                if active_tool is None:
                    active_tool = {
                        "index": tc.get("index", 0),
                        "id": tc.get("id") or "",
                        "type": tc.get("type") or "function",
                        "name": fn.get("name") or "",
                        "arguments_parts": [],
                        "chunk_count": 0,
                    }
                    tools.append(active_tool)
                active_tool["chunk_count"] += 1
                if fn.get("arguments"):
                    active_tool["arguments_parts"].append(fn["arguments"])

        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]

        if frame.get("usage"):
            u = frame["usage"]
            pt = u.get("prompt_tokens", 0)
            ct = u.get("completion_tokens", 0)
            usage = {
                "prompt_tokens": pt,
                "uncached_prompt_tokens": pt,
                "cached_tokens": 0,
                "completion_tokens": ct,
                "visible_completion_tokens": ct,
                "reasoning_tokens": 0,
                "total_tokens": u.get("total_tokens", pt + ct),
            }

    assembled_tools = []
    for slot in tools:
        raw_args = "".join(slot["arguments_parts"])
        try:
            parsed_args = json.loads(raw_args) if raw_args else {}
        except Exception as exc:
            raise SseError(f"invalid tool arguments: {exc}") from exc
        assembled_tools.append({
            "index": slot["index"],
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
            w = len(tc["name"].encode("utf-8")) + len(tc["arguments_raw"].encode("utf-8"))
            items.append({
                "target": f"tool_call:{tc['index']}",
                "tool_call_id": tc["id"],
                "name": tc["name"],
                "utf8_bytes": w,
            })
        total_bytes = sum(it["utf8_bytes"] for it in items)
        vis = usage["visible_completion_tokens"]
        for it in items:
            it["attributed_tokens"] = (vis * it["utf8_bytes"] // total_bytes) if total_bytes else 0
        cost_pico = None
        cost_micro = None
        if pricing:
            cost_pico = int(usage["prompt_tokens"] * float(pricing["input_per_m"]) + usage["completion_tokens"] * float(pricing["output_per_m"]))
            cost_micro = int(round(cost_pico / 1_000_000.0))
        attribution = {
            "visible_output_bytes": total_bytes,
            "unattributed_output_tokens": 0 if total_bytes else vis,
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
            "role": role,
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
        res = reassemble_stream(
            raw_chunks,
            require_done=case.get("require_done", True),
            event_filter=case.get("event_filter"),
            pricing=case.get("pricing"),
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
