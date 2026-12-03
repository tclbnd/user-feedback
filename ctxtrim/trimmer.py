"""Basic FIFO conversation trimming prototype."""
from copy import deepcopy
from .tokens import ContextTrimError, estimate_message_tokens, normalize_config, validate_messages


def merge_consecutive_messages(messages, separator="\n\n"):
    return deepcopy(messages), []


def group_atomic_blocks(messages, config):
    return [{"kind": "message", "messages": [m], "tokens": estimate_message_tokens(m, config)} for m in messages]


def _format_msg(msg, cfg, pinned):
    out = {"id": msg["id"], "role": msg["role"], "content": deepcopy(msg.get("content")),
           "tokens": estimate_message_tokens(msg, cfg), "pinned": pinned}
    for key in ("name", "tool_calls", "tool_call_id"):
        if key in msg:
            out[key] = deepcopy(msg[key])
    return out


def trim_conversation(messages, raw_config):
    cfg = normalize_config(raw_config, require_max_tokens=True)
    items = validate_messages(messages)
    pinned = items[:1] if items and items[0].get("role") == "system" else []
    rest = items[1:] if pinned else items[:]
    pinned_tokens = sum(estimate_message_tokens(m, cfg) for m in pinned)
    first_user_id = next((m["id"] for m in rest if m.get("role") == "user"), None)
    kept, dropped = list(rest), []
    total = pinned_tokens + sum(estimate_message_tokens(m, cfg) for m in kept) + cfg["reply_priming_tokens"]
    while total > cfg["max_tokens"] and kept:
        evicted = kept.pop(0)
        dropped.append(evicted["id"])
        total -= estimate_message_tokens(evicted, cfg)
    out_msgs = [_format_msg(m, cfg, True) for m in pinned] + [_format_msg(m, cfg, False) for m in kept]
    kept_ids = {m["id"] for m in out_msgs}
    return {
        "op": "trim", "max_tokens": cfg["max_tokens"], "reserve_output_tokens": cfg["reserve_output_tokens"],
        "available_budget": cfg["max_tokens"] - cfg["reserve_output_tokens"], "strategy": cfg["strategy"],
        "input_message_count": len(items), "post_merge_message_count": len(items),
        "kept_message_count": len(out_msgs), "dropped_message_count": len(dropped),
        "dropped_block_count": len(dropped), "dropped_message_ids": dropped, "merged_groups": [],
        "pinned_tokens": pinned_tokens, "total_tokens": total,
        "first_user_preserved": None if first_user_id is None else (first_user_id in kept_ids),
        "messages": out_msgs,
    }


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
        return {"name": default_name, "valid": False, "error": "invalid case", "results": []}
    name, results = case.get("name", default_name), []
    try:
        for op_obj in case["operations"]:
            op = op_obj.get("op")
            if op == "estimate":
                cfg = normalize_config(op_obj.get("config"))
                items = validate_messages(op_obj.get("messages", []))
                out = [_format_msg(m, cfg, i == 0 and m.get("role") == "system") for i, m in enumerate(items)]
                results.append({"op": "estimate", "message_count": len(items), "reply_priming_tokens": cfg["reply_priming_tokens"],
                                "total_tokens": sum(m["tokens"] for m in out) + cfg["reply_priming_tokens"],
                                "atomic_block_count": len(items), "messages": out})
            elif op == "trim":
                results.append(trim_conversation(op_obj.get("messages", []), op_obj.get("config")))
            else:
                raise ContextTrimError(f"unknown op: {op}")
    except ContextTrimError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
