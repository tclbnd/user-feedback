"""Basic token estimation prototype."""


class ContextTrimError(ValueError):
    """Raised on malformed input."""


def normalize_config(raw_config, *, require_max_tokens=False):
    raw = raw_config or {}
    if require_max_tokens and raw.get("max_tokens") is None:
        raise ContextTrimError("max_tokens required")
    return {
        "max_tokens": raw.get("max_tokens"), "reserve_output_tokens": raw.get("reserve_output_tokens", 0),
        "strategy": raw.get("strategy", "fifo"), "merge_consecutive": raw.get("merge_consecutive", False),
        "merge_separator": raw.get("merge_separator", "\n\n"), "message_overhead": raw.get("message_overhead", 4),
        "reply_priming_tokens": raw.get("reply_priming_tokens", 3),
        "image_low_tokens": raw.get("image_low_tokens", 85), "image_high_tokens": raw.get("image_high_tokens", 255),
    }


def estimate_text_tokens(text):
    return 0 if not text else len(text) // 4


def estimate_part_tokens(part, config=None):
    return estimate_text_tokens(part.get("text", "")) if isinstance(part, dict) and part.get("type") == "text" else 0


def validate_messages(messages):
    if not isinstance(messages, list):
        raise ContextTrimError("messages must be a list")
    return [{**raw, "id": raw.get("id", f"m{idx}")} for idx, raw in enumerate(messages)]


def estimate_message_tokens(msg, config=None):
    cfg = config or normalize_config(None)
    content = msg.get("content")
    if isinstance(content, str):
        body = estimate_text_tokens(content)
    elif isinstance(content, list):
        body = sum(estimate_part_tokens(p, cfg) for p in content)
    else:
        body = 0
    return cfg["message_overhead"] + body
