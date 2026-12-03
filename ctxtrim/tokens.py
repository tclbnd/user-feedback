"""Deterministic token estimation, config normalization, and message validation."""

ROLES = ("system", "developer", "user", "assistant", "tool")
PINNED_ROLES = ("system", "developer")
IMAGE_DETAILS = ("low", "high", "auto")
STRATEGIES = ("fifo", "keep_first_user")


class ContextTrimError(ValueError):
    """Raised on malformed input or unsatisfiable budgets."""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _int_option(raw, key, default, minimum):
    value = raw.get(key, default)
    if not _is_int(value):
        raise ContextTrimError(f"{key} must be an integer (booleans and floats are rejected)")
    if value < minimum:
        raise ContextTrimError(f"{key} must be >= {minimum}")
    return value


def normalize_config(raw_config, *, require_max_tokens=False):
    if raw_config is None:
        raw = {}
    elif isinstance(raw_config, dict):
        raw = raw_config
    else:
        raise ContextTrimError("config must be an object")
    max_tokens = raw.get("max_tokens")
    if max_tokens is None:
        if require_max_tokens:
            raise ContextTrimError("max_tokens is required for trim")
    elif not _is_int(max_tokens) or max_tokens < 1:
        raise ContextTrimError("max_tokens must be an integer >= 1")
    strategy = raw.get("strategy", "fifo")
    if strategy not in STRATEGIES:
        raise ContextTrimError(f"strategy must be one of {STRATEGIES}")
    merge_consecutive = raw.get("merge_consecutive", False)
    if not isinstance(merge_consecutive, bool):
        raise ContextTrimError("merge_consecutive must be a boolean")
    merge_separator = raw.get("merge_separator", "\n\n")
    if not isinstance(merge_separator, str):
        raise ContextTrimError("merge_separator must be a string")
    return {
        "max_tokens": max_tokens,
        "reserve_output_tokens": _int_option(raw, "reserve_output_tokens", 0, 0),
        "strategy": strategy,
        "merge_consecutive": merge_consecutive,
        "merge_separator": merge_separator,
        "message_overhead": _int_option(raw, "message_overhead", 4, 0),
        "reply_priming_tokens": _int_option(raw, "reply_priming_tokens", 3, 0),
        "image_low_tokens": _int_option(raw, "image_low_tokens", 85, 1),
        "image_high_tokens": _int_option(raw, "image_high_tokens", 255, 1),
    }


def estimate_text_tokens(text):
    """Deterministic UTF-8 byte based estimate: 0 for "", else ceil(bytes / 4)."""
    if not isinstance(text, str):
        raise ContextTrimError("text must be a string")
    if text == "":
        return 0
    return (len(text.encode("utf-8")) + 3) // 4


def estimate_part_tokens(part, config=None):
    cfg = config or normalize_config(None)
    if not isinstance(part, dict):
        raise ContextTrimError("content part must be an object")
    ptype = part.get("type")
    if ptype == "text":
        return estimate_text_tokens(part.get("text", ""))
    if ptype == "image_url":
        image = part.get("image_url")
        detail = image.get("detail", "high") if isinstance(image, dict) else "high"
        return cfg["image_low_tokens"] if detail == "low" else cfg["image_high_tokens"]
    raise ContextTrimError(f"unknown content part type: {ptype!r}")


def estimate_message_tokens(msg, config=None):
    cfg = config or normalize_config(None)
    total = cfg["message_overhead"]
    name = msg.get("name")
    if name is not None:
        total += 1 + estimate_text_tokens(name)
    content = msg.get("content")
    if isinstance(content, str):
        total += estimate_text_tokens(content)
    elif isinstance(content, list):
        total += sum(estimate_part_tokens(part, cfg) for part in content)
    for call in msg.get("tool_calls") or []:
        total += 6 + estimate_text_tokens(call["name"]) + estimate_text_tokens(call["arguments"])
    if msg.get("role") == "tool":
        total += 2 + estimate_text_tokens(msg.get("tool_call_id", ""))
    return total


def _validate_parts(content, mid):
    if not isinstance(content, list) or not content:
        raise ContextTrimError(f"message {mid}: content parts must be a non-empty list")
    for part in content:
        if not isinstance(part, dict):
            raise ContextTrimError(f"message {mid}: content part must be an object")
        ptype = part.get("type")
        if ptype == "text":
            if not isinstance(part.get("text"), str):
                raise ContextTrimError(f"message {mid}: text part requires a string 'text'")
        elif ptype == "image_url":
            image = part.get("image_url")
            if not isinstance(image, dict):
                raise ContextTrimError(f"message {mid}: image_url part requires an object 'image_url'")
            url = image.get("url")
            if not isinstance(url, str) or not url:
                raise ContextTrimError(f"message {mid}: image_url requires a non-empty string 'url'")
            if image.get("detail", "high") not in IMAGE_DETAILS:
                raise ContextTrimError(f"message {mid}: image detail must be one of {IMAGE_DETAILS}")
        else:
            raise ContextTrimError(f"message {mid}: unknown content part type {ptype!r}")


def _validate_one(raw, idx, seen_ids):
    if not isinstance(raw, dict):
        raise ContextTrimError(f"message at index {idx} must be an object")
    msg = dict(raw)
    mid = msg.get("id", f"m{idx}")
    if not isinstance(mid, str) or not mid:
        raise ContextTrimError(f"message at index {idx}: id must be a non-empty string")
    if mid in seen_ids:
        raise ContextTrimError(f"duplicate message id: {mid}")
    seen_ids.add(mid)
    msg["id"] = mid
    role = msg.get("role")
    if role not in ROLES:
        raise ContextTrimError(f"message {mid}: role must be one of {ROLES}")
    name = msg.get("name")
    if name is not None and (not isinstance(name, str) or not name):
        raise ContextTrimError(f"message {mid}: name must be a non-empty string or null")
    tool_calls = msg.get("tool_calls")
    if tool_calls is not None and role != "assistant":
        raise ContextTrimError(f"message {mid}: tool_calls only allowed on assistant messages")
    if tool_calls is not None:
        if not isinstance(tool_calls, list):
            raise ContextTrimError(f"message {mid}: tool_calls must be a list")
        for call in tool_calls:
            if not isinstance(call, dict):
                raise ContextTrimError(f"message {mid}: tool_call must be an object")
            if not isinstance(call.get("id"), str) or not call["id"]:
                raise ContextTrimError(f"message {mid}: tool_call requires a non-empty string id")
            if not isinstance(call.get("name"), str) or not call["name"]:
                raise ContextTrimError(f"message {mid}: tool_call requires a non-empty string name")
            if not isinstance(call.get("arguments"), str):
                raise ContextTrimError(f"message {mid}: tool_call requires string arguments")
    if role == "tool":
        tcid = msg.get("tool_call_id")
        if not isinstance(tcid, str) or not tcid:
            raise ContextTrimError(f"message {mid}: tool role requires a non-empty string tool_call_id")
    elif msg.get("tool_call_id") is not None:
        raise ContextTrimError(f"message {mid}: tool_call_id is forbidden on role {role}")
    content = msg.get("content")
    if role in ("system", "developer", "tool"):
        if not isinstance(content, str):
            raise ContextTrimError(f"message {mid}: content must be a string for role {role}")
    elif role == "user":
        if isinstance(content, list):
            _validate_parts(content, mid)
        elif not isinstance(content, str):
            raise ContextTrimError(f"message {mid}: user content must be a string or non-empty part list")
    else:  # assistant
        if tool_calls:
            if content is not None and not isinstance(content, str):
                _validate_parts(content, mid)
        elif isinstance(content, list):
            _validate_parts(content, mid)
        elif not isinstance(content, str):
            raise ContextTrimError(
                f"message {mid}: assistant content must be a string or non-empty part list "
                "when tool_calls is absent/empty")
    return msg


def _check_tool_chains(items):
    seen_call_ids = set()
    for msg in items:
        for call in msg.get("tool_calls") or []:
            if call["id"] in seen_call_ids:
                raise ContextTrimError(f"duplicate tool_call id: {call['id']}")
            seen_call_ids.add(call["id"])
    idx, count = 0, len(items)
    while idx < count:
        msg = items[idx]
        calls = msg.get("tool_calls") or []
        if msg["role"] == "assistant" and calls:
            expected = [call["id"] for call in calls]
            got = []
            nxt = idx + 1
            while nxt < count and items[nxt]["role"] == "tool":
                got.append(items[nxt]["tool_call_id"])
                nxt += 1
            if len(got) < len(expected):
                missing = [cid for cid in expected if cid not in got]
                raise ContextTrimError(
                    f"assistant message {msg['id']}: missing tool responses for {missing}")
            if len(got) > len(expected):
                raise ContextTrimError(
                    f"assistant message {msg['id']}: too many tool responses "
                    f"(expected {len(expected)}, got {len(got)})")
            if len(set(got)) != len(got):
                raise ContextTrimError(
                    f"assistant message {msg['id']}: duplicate tool_call_id in tool responses")
            if set(got) != set(expected):
                raise ContextTrimError(
                    f"assistant message {msg['id']}: tool responses {sorted(got)} do not match "
                    f"tool_calls {sorted(expected)}")
            idx = nxt
        elif msg["role"] == "tool":
            raise ContextTrimError(
                f"orphan tool message {msg['id']}: no preceding assistant tool_calls for "
                f"tool_call_id {msg['tool_call_id']}")
        else:
            idx += 1


def validate_messages(messages):
    """Validate schema and atomic tool-call chains; return copies with resolved ids."""
    if not isinstance(messages, list):
        raise ContextTrimError("messages must be a list")
    seen_ids = set()
    items = [_validate_one(raw, idx, seen_ids) for idx, raw in enumerate(messages)]
    _check_tool_chains(items)
    return items
