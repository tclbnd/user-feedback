"""Replay the sequential order-fulfillment path."""
import hashlib
import json


def dispatch(step, commands, states):
    sid = step["id"]
    command = {
        "seq": len(commands) + 1, "step": sid,
        "phase": "forward", "attempt": 1, "action": step["action"],
    }
    commands.append(command)
    states[sid] = "RUNNING"
    return command


def run(data):
    raw_steps = data["steps"]
    steps = [step for group in raw_steps for step in (group if isinstance(group, list) else [group])]
    if not steps:
        raise ValueError("empty workflow")
    states = dict.fromkeys((step["id"] for step in steps), "WAITING")
    status, pivot = "RUNNING", None
    cursor = 0
    commands, receipts = [], []
    pending = dispatch(steps[0], commands, states)
    for receipt in data["events"]:
        receipts.append(receipt)
        if not pending:
            continue
        if receipt.get("phase") != "forward" or receipt.get("step") != pending["step"]:
            continue
        if receipt.get("attempt") != pending["attempt"]:
            continue

        step = steps[cursor]
        sid = step["id"]
        pending = None
        if receipt.get("result") != "ok":
            states[sid], status = "FAILED", "FAILED"
            break

        states[sid] = "COMMITTED"
        if step["kind"] == "pivot":
            pivot = sid
        cursor += 1
        if cursor == len(steps):
            status = "COMMITTED"
        else:
            pending = dispatch(steps[cursor], commands, states)

    definition = json.dumps(raw_steps, sort_keys=True, separators=(",", ":"))
    return {
        "name": data["name"],
        "error": None,
        "status": status,
        "pivot": pivot,
        "steps": states,
        "commands": commands,
        "pending": [pending] if pending else [],
        "trace": [],
        "wal": {"workflow": hashlib.sha256(definition.encode("ascii")).hexdigest(), "events": receipts},
    }


def run_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return run(json.load(handle))
    except (KeyError, TypeError, ValueError, OSError):
        return {"error": "INVALID_FIXTURE"}
