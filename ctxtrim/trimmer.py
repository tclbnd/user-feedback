"""Pinning, consecutive merging, atomic grouping, and budget trimming pipeline."""
from copy import deepcopy

from .tokens import (
    ContextTrimError, PINNED_ROLES, estimate_message_tokens,
    normalize_config, validate_messages,
)

MERGEABLE_ROLES = ("user", "assistant")


def _can_merge(first, second):
    if first["role"] != second["role"] or first["role"] not in MERGEABLE_ROLES:
        return False
    if first.get("tool_calls") or second.get("tool_calls"):
        return False
    if not isinstance(first.get("content"), str) or not isinstance(second.get("content"), str):
        return False
    return first.get("name") == second.get("name")


def merge_consecutive_messages(messages, separator="\n\n"):
    """Merge adjacent plain-text user/assistant messages with identical name.

    Returns (merged_messages, merged_groups); merged_groups lists the combined
    original ids for every merged chain of length >= 2.
    """
    merged, groups = [], []
    for msg in messages:
        if merged and _can_merge(merged[-1], msg):
            target = merged[-1]
            target["content"] = target["content"] + separator + msg["content"]
            if groups and groups[-1][0] == target["id"]:
                groups[-1].append(msg["id"])
            else:
                groups.append([target["id"], msg["id"]])
        else:
            merged.append(deepcopy(msg))
    return merged, groups


def group_atomic_blocks(messages, config):
    """Group each assistant tool_calls message with its tool responses into one block."""
    blocks, idx, count = [], 0, len(messages)
    while idx < count:
        msg = messages[idx]
        if msg["role"] == "assistant" and msg.get("tool_calls"):
            group = [msg]
            nxt = idx + 1
            while nxt < count and messages[nxt]["role"] == "tool":
                group.append(messages[nxt])
                nxt += 1
            blocks.append({
                "kind": "tool_group",
                "messages": group,
                "tokens": sum(estimate_message_tokens(m, config) for m in group),
            })
            idx = nxt
        else:
            blocks.append({
                "kind": "message",
                "messages": [msg],
                "tokens": estimate_message_tokens(msg, config),
            })
            idx += 1
    return blocks


def _format_msg(msg, cfg, pinned):
    out = {"id": msg["id"], "role": msg["role"], "content": deepcopy(msg.get("content")),
           "tokens": estimate_message_tokens(msg, cfg), "pinned": pinned}
    if msg.get("name") is not None:
        out["name"] = msg["name"]
    if msg.get("tool_calls"):
        out["tool_calls"] = deepcopy(msg["tool_calls"])
    if msg["role"] == "tool":
        out["tool_call_id"] = msg["tool_call_id"]
    return out


def trim_conversation(messages, raw_config):
    cfg = normalize_config(raw_config, require_max_tokens=True)
    available = cfg["max_tokens"] - cfg["reserve_output_tokens"]
    if available < 0:
        raise ContextTrimError(
            "available_budget must be >= 0: reserve_output_tokens exceeds max_tokens")
    items = validate_messages(messages)

    # 1. Pin system/developer messages at the top in original relative order.
    pinned = [m for m in items if m["role"] in PINNED_ROLES]
    rest = [m for m in items if m["role"] not in PINNED_ROLES]
    pinned_tokens = sum(estimate_message_tokens(m, cfg) for m in pinned)
    priming = cfg["reply_priming_tokens"]
    if pinned_tokens + priming > available:
        raise ContextTrimError(
            "pinned system/developer messages plus reply priming exceed available budget")

    # 2. Optional consecutive plain-text merging.
    merged_groups = []
    if cfg["merge_consecutive"]:
        rest, merged_groups = merge_consecutive_messages(rest, cfg["merge_separator"])
    post_merge_count = len(rest)

    # 3. Atomic grouping.
    blocks = group_atomic_blocks(rest, cfg)

    # 4. Trim to fit the effective budget.
    first_user_id = next((m["id"] for m in items if m["role"] == "user"), None)
    protected = next(
        (i for i, block in enumerate(blocks)
         if any(m["role"] == "user" for m in block["messages"])),
        None,
    )
    kept = list(blocks)
    dropped_ids, dropped_block_count = [], 0

    def total_tokens():
        return pinned_tokens + sum(b["tokens"] for b in kept) + priming

    while kept and total_tokens() > available:
        if cfg["strategy"] == "keep_first_user" and protected is not None:
            others = [i for i in range(len(kept)) if i != protected]
            idx = others[0] if others else protected
        else:
            idx = 0
        block = kept.pop(idx)
        dropped_block_count += 1
        dropped_ids.extend(m["id"] for m in block["messages"])
        if protected is not None:
            if idx < protected:
                protected -= 1
            elif idx == protected:
                protected = None

    out_msgs = [_format_msg(m, cfg, True) for m in pinned]
    for block in kept:
        out_msgs.extend(_format_msg(m, cfg, False) for m in block["messages"])
    kept_ids = {m["id"] for m in out_msgs}
    return {
        "op": "trim",
        "max_tokens": cfg["max_tokens"],
        "reserve_output_tokens": cfg["reserve_output_tokens"],
        "available_budget": available,
        "strategy": cfg["strategy"],
        "input_message_count": len(items),
        "post_merge_message_count": post_merge_count,
        "kept_message_count": len(out_msgs),
        "dropped_message_count": len(dropped_ids),
        "dropped_block_count": dropped_block_count,
        "dropped_message_ids": dropped_ids,
        "merged_groups": merged_groups,
        "pinned_tokens": pinned_tokens,
        "total_tokens": total_tokens(),
        "first_user_preserved": None if first_user_id is None else first_user_id in kept_ids,
        "messages": out_msgs,
    }


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict):
        return {"name": default_name, "valid": False, "error": "case must be an object", "results": []}
    name = case.get("name")
    if not isinstance(name, str) or not name:
        name = default_name
    operations = case.get("operations")
    if not isinstance(operations, list) or not operations:
        return {"name": name, "valid": False,
                "error": "operations must be a non-empty list", "results": []}
    results = []
    try:
        for op_obj in operations:
            if not isinstance(op_obj, dict):
                raise ContextTrimError("operation must be an object")
            op = op_obj.get("op")
            if op == "estimate":
                cfg = normalize_config(op_obj.get("config"))
                items = validate_messages(op_obj.get("messages", []))
                blocks = group_atomic_blocks(items, cfg)
                out = [_format_msg(m, cfg, m["role"] in PINNED_ROLES) for m in items]
                results.append({
                    "op": "estimate",
                    "message_count": len(items),
                    "reply_priming_tokens": cfg["reply_priming_tokens"],
                    "total_tokens": sum(m["tokens"] for m in out) + cfg["reply_priming_tokens"],
                    "atomic_block_count": len(blocks),
                    "messages": out,
                })
            elif op == "trim":
                results.append(trim_conversation(op_obj.get("messages", []), op_obj.get("config")))
            else:
                raise ContextTrimError(f"unknown op: {op!r}")
    except ContextTrimError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
