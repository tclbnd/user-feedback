"""Replay agent tool-call events through a result cache."""
import hashlib
import json
from collections import OrderedDict


class CaseError(ValueError):
    """Raised when a case file is structurally invalid."""


def fingerprint(tool, args):
    text = json.dumps({"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate(payload):
    if not isinstance(payload, dict):
        raise CaseError("case must be a JSON object")
    if not isinstance(payload.get("name"), str) or not payload["name"]:
        raise CaseError("name must be a non-empty string")
    tools = payload.get("tools")
    if not isinstance(tools, dict) or not tools:
        raise CaseError("tools must be a non-empty object")
    for name, spec in tools.items():
        if not isinstance(spec, dict) or spec.get("mode") not in ("readonly", "mutating"):
            raise CaseError(f"tools.{name}.mode must be readonly or mutating")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty list")
    for index, event in enumerate(events):
        if not isinstance(event, dict) or event.get("op") not in ("begin", "finish"):
            raise CaseError(f"events[{index}].op must be begin or finish")
        if event["op"] == "begin":
            if event.get("tool") not in tools:
                raise CaseError(f"events[{index}].tool is not declared")
            if tools[event["tool"]]["mode"] == "mutating" and not event.get("key"):
                raise CaseError(f"events[{index}].key is required for mutating tools")


class ResultCache:
    def __init__(self, payload):
        self.tools = payload["tools"]
        self.max_entries = payload.get("max_entries", 16)
        self.entries = OrderedDict()
        self.pending = {}
        self.versions = {}

    def slot_for(self, event):
        if self.tools[event["tool"]]["mode"] == "mutating":
            return (event["tenant"], event["key"])
        return (event["tenant"], event["tool"], json.dumps(event.get("args", {})))

    def begin(self, event):
        args = event.get("args", {})
        row = {"id": event["id"], "op": "begin", "decision": None, "error": None,
               "fingerprint": fingerprint(event["tool"], args), "replay_of": None, "evicted": []}
        slot = self.slot_for(event)
        entry = self.entries.get(slot)
        if entry is not None and entry["done"] and event["at"] <= entry["expires"] and entry["args"] == args:
            row["decision"] = "REPLAY"
            row["replay_of"] = entry["id"]
            return row
        if slot not in self.entries and len(self.entries) >= self.max_entries:
            _, old = self.entries.popitem(last=False)
            row["evicted"].append(old["id"])
        self.entries[slot] = {
            "id": event["id"],
            "args": args,
            "tool": event["tool"],
            "resources": event.get("resources", []),
            "done": False,
            "expires": None,
        }
        self.pending[event["id"]] = slot
        row["decision"] = "EXECUTE"
        return row

    def finish(self, event):
        row = {"id": event["id"], "op": "finish", "error": None, "stored": False, "bumped": []}
        slot = self.pending.pop(event["id"], None)
        if slot is None or slot not in self.entries:
            row["error"] = "UNKNOWN_CALL"
            return row
        entry = self.entries[slot]
        spec = self.tools[entry["tool"]]
        entry["done"] = True
        entry["status"] = event.get("status")
        entry["expires"] = event["at"] + spec.get("ttl", 60)
        row["stored"] = True
        if spec["mode"] == "mutating":
            for key in entry["resources"]:
                self.versions[key] = self.versions.get(key, 0) + 1
                row["bumped"].append(key)
        return row


def evaluate_case(payload):
    validate(payload)
    cache = ResultCache(payload)
    rows = []
    for event in payload["events"]:
        if event["op"] == "begin":
            rows.append(cache.begin(event))
        else:
            rows.append(cache.finish(event))
    versions = {key: cache.versions[key] for key in sorted(cache.versions)}
    return {"name": payload["name"], "valid": True, "error": None, "events": rows, "versions": versions}
