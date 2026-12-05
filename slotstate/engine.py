"""Starter naive slotstate implementation."""
from __future__ import annotations

import copy


class SlotSchemaError(ValueError):
    """Raised when schema, config, or turn payload violates contract."""


def apply_turn(state: dict, schema: dict, config: dict, turn: dict) -> dict:
    action = turn.get("action")
    turn_id = turn.get("turn_id")
    if action == "update":
        events = []
        for item in turn.get("updates", []):
            slot = item["slot"]
            op = item.get("op", "set")
            if op == "set":
                state["slots"][slot]["value"] = copy.deepcopy(item.get("value"))
            elif op == "clear":
                state["slots"][slot]["value"] = None
            state["slots"][slot]["confidence"] = item.get("confidence")
            state["slots"][slot]["source"] = turn.get("source")
            state["slots"][slot]["updated_turn"] = turn_id
            events.append({"slot": slot, "op": op, "status": "applied", "reason": None})
        state["snapshots"][turn_id] = copy.deepcopy(state["slots"])
        state["active_snapshots"].append(turn_id)
        missing = sorted(k for k, d in schema.items() if d.get("required") and state["slots"][k]["value"] is None)
        return {"turn_id": turn_id, "action": "update", "events": events, "missing_required": missing}
    raise SlotSchemaError(f"unsupported action: {action}")


def replay_session(schema: dict, turns: list, config: dict | None = None) -> dict:
    cfg = config or {}
    state = {
        "slots": {
            k: {"value": None, "locked": False, "confidence": None, "source": None, "updated_turn": None}
            for k in sorted(schema)
        },
        "snapshots": {},
        "active_snapshots": [],
    }
    turn_logs = [apply_turn(state, schema, cfg, t) for t in turns]
    missing = sorted(k for k, d in schema.items() if d.get("required") and state["slots"][k]["value"] is None)
    return {
        "op": "replay",
        "turns": turn_logs,
        "final_slots": {k: state["slots"][k] for k in sorted(state["slots"])},
        "missing_required": missing,
        "ready": len(missing) == 0,
        "active_snapshots": list(state["active_snapshots"]),
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise SlotSchemaError("case name must be non-empty string")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise SlotSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "replay":
            raise SlotSchemaError("only replay op is supported")
        results.append(replay_session(item["schema"], item["turns"], item.get("config")))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
