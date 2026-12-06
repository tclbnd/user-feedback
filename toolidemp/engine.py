"""Replay agent tool-call events through a result cache."""
import hashlib
import json
import math


class CaseError(ValueError):
    """Raised when a case file is structurally invalid."""


def _es_number(value):
    """ECMAScript Number::toString for a finite float (RFC 8785 numbers)."""
    if value == 0:
        return "0"
    if value < 0:
        return "-" + _es_number(-value)
    text = repr(value)
    if "e" in text or "E" in text:
        mant, _, exp = text.lower().partition("e")
        exp = int(exp)
    else:
        mant, exp = text, 0
    if "." in mant:
        ip, _, fp = mant.partition(".")
    else:
        ip, fp = mant, ""
    digits = str(int((ip + fp) or "0"))
    n = exp - len(fp) + len(digits)
    digits = digits.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        return digits + "0" * (n - k)
    if 0 < n <= 21:
        return digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return "0." + "0" * (-n) + digits
    sign = "+" if n - 1 >= 0 else "-"
    if k == 1:
        return digits + "e" + sign + str(abs(n - 1))
    return digits[0] + "." + digits[1:] + "e" + sign + str(abs(n - 1))


def jcs(value):
    """RFC 8785 (JCS) canonical serialization of a JSON value."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return _es_number(float(value))
    if isinstance(value, float):
        return _es_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + jcs(value[k]) for k in keys) + "}"
    raise CaseError("value is not representable in JCS")


def fingerprint(tool, args):
    text = jcs({"tool": tool, "args": args})
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _check_numbers(value, path):
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        try:
            number = float(value)
        except OverflowError:
            raise CaseError(f"{path} exceeds the double range")
        if not math.isfinite(number):
            raise CaseError(f"{path} exceeds the double range")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CaseError(f"{path} must be a finite number")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_numbers(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _check_numbers(item, f"{path}.{key}")
        return
    raise CaseError(f"{path} has an unsupported value")


def validate(payload):
    if not isinstance(payload, dict):
        raise CaseError("case must be a JSON object")
    extra = set(payload) - {"name", "max_entries", "volatile_fields", "tools", "events"}
    if extra:
        raise CaseError(f"unexpected top-level keys: {sorted(extra)}")
    if not isinstance(payload.get("name"), str) or not payload["name"]:
        raise CaseError("name must be a non-empty string")
    max_entries = payload.get("max_entries")
    if not _is_int(max_entries) or max_entries < 1:
        raise CaseError("max_entries must be a positive integer")
    volatile = payload.get("volatile_fields", ["trace_id"])
    if not isinstance(volatile, list) or not all(isinstance(item, str) for item in volatile):
        raise CaseError("volatile_fields must be an array of strings")
    tools = payload.get("tools")
    if not isinstance(tools, dict) or not tools:
        raise CaseError("tools must be a non-empty object")
    for name, spec in tools.items():
        if not isinstance(spec, dict) or spec.get("mode") not in ("readonly", "mutating"):
            raise CaseError(f"tools.{name}.mode must be readonly or mutating")
        if not _is_int(spec.get("ttl")) or spec["ttl"] < 1:
            raise CaseError(f"tools.{name}.ttl must be a positive integer")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty list")
    seen_ids = set()
    previous_at = None
    for index, event in enumerate(events):
        if not isinstance(event, dict) or event.get("op") not in ("begin", "finish"):
            raise CaseError(f"events[{index}].op must be begin or finish")
        if not isinstance(event.get("id"), str) or not event["id"]:
            raise CaseError(f"events[{index}].id must be a non-empty string")
        at = event.get("at")
        if not _is_int(at) or at < 0:
            raise CaseError(f"events[{index}].at must be a non-negative integer")
        if previous_at is not None and at < previous_at:
            raise CaseError(f"events[{index}].at must be non-decreasing")
        previous_at = at
        if event["op"] == "finish":
            if event.get("status") not in ("ok", "rejected", "transient_error"):
                raise CaseError(f"events[{index}].status must be ok, rejected or transient_error")
            continue
        if event["id"] in seen_ids:
            raise CaseError(f"events[{index}].id duplicates an earlier begin")
        seen_ids.add(event["id"])
        if event.get("tool") not in tools:
            raise CaseError(f"events[{index}].tool is not declared")
        if not isinstance(event.get("tenant"), str) or not event["tenant"]:
            raise CaseError(f"events[{index}].tenant must be a non-empty string")
        if not isinstance(event.get("args"), dict):
            raise CaseError(f"events[{index}].args must be an object")
        resources = event.get("resources")
        if not isinstance(resources, list) or not all(isinstance(item, str) for item in resources):
            raise CaseError(f"events[{index}].resources must be an array of strings")
        if tools[event["tool"]]["mode"] == "mutating":
            if not isinstance(event.get("key"), str) or not event["key"]:
                raise CaseError(f"events[{index}].key is required for mutating tools")
        elif "key" in event:
            raise CaseError(f"events[{index}].key is not allowed for readonly tools")
        _check_numbers(event["args"], f"events[{index}].args")


class ResultCache:
    def __init__(self, payload):
        self.tools = payload["tools"]
        self.volatile = set(payload.get("volatile_fields", ["trace_id"]))
        self.max_entries = payload["max_entries"]
        self.entries = {}
        self.pending = {}
        self.versions = {}
        self.clock = 0

    def _related(self, first, second):
        return first == second or first.startswith(second + "/") or second.startswith(first + "/")

    def _stamp(self, resources):
        return {res: sum(count for key, count in self.versions.items() if self._related(res, key))
                for res in resources}

    def _valid_terminal(self, entry, at):
        if not entry["done"] or at >= entry["expires"]:
            return False
        if entry["mode"] == "readonly" and entry["stamp"] != self._stamp(entry["resources"]):
            return False
        return True

    def _make_room(self, row, at):
        for slot in [slot for slot, entry in self.entries.items()
                     if entry["done"] and not self._valid_terminal(entry, at)]:
            del self.entries[slot]
        if len(self.entries) < self.max_entries:
            return True
        terminals = [(entry["used"], slot) for slot, entry in self.entries.items() if entry["done"]]
        if not terminals:
            return False
        _, slot = min(terminals)
        row["evicted"].append(self.entries[slot]["id"])
        del self.entries[slot]
        return True

    def begin(self, event):
        tool = event["tool"]
        spec = self.tools[tool]
        args = {key: value for key, value in event["args"].items() if key not in self.volatile}
        fp = fingerprint(tool, args)
        row = {"id": event["id"], "op": "begin", "decision": None, "error": None,
               "fingerprint": fp, "replay_of": None, "evicted": []}
        if spec["mode"] == "mutating":
            slot = ("m", event["tenant"], event["key"])
        else:
            slot = ("r", event["tenant"], tool, fp)
        entry = self.entries.get(slot)
        if entry is not None and entry["done"] and not self._valid_terminal(entry, event["at"]):
            del self.entries[slot]
            entry = None
        if entry is not None:
            if spec["mode"] == "mutating" and entry["fingerprint"] != fp:
                row["error"] = "IDEMPOTENCY_FINGERPRINT_MISMATCH"
                return row
            if not entry["done"]:
                row["error"] = "CONCURRENT_IN_FLIGHT"
                return row
            self.clock += 1
            entry["used"] = self.clock
            row["decision"] = "REPLAY"
            row["replay_of"] = entry["id"]
            return row
        if not self._make_room(row, event["at"]):
            row["error"] = "CAPACITY_EXHAUSTED"
            return row
        self.clock += 1
        self.entries[slot] = {
            "id": event["id"],
            "tool": tool,
            "mode": spec["mode"],
            "fingerprint": fp,
            "resources": list(event["resources"]),
            "done": False,
            "expires": None,
            "used": self.clock,
            "stamp": self._stamp(event["resources"]),
        }
        self.pending[event["id"]] = slot
        row["decision"] = "EXECUTE"
        return row

    def finish(self, event):
        row = {"id": event["id"], "op": "finish", "error": None, "stored": False, "bumped": []}
        slot = self.pending.pop(event["id"], None)
        entry = self.entries.get(slot) if slot is not None else None
        if entry is None or entry["id"] != event["id"]:
            row["error"] = "UNKNOWN_CALL"
            return row
        if event["status"] == "transient_error":
            del self.entries[slot]
            return row
        entry["done"] = True
        entry["expires"] = event["at"] + self.tools[entry["tool"]]["ttl"]
        if entry["mode"] == "mutating":
            row["stored"] = True
            if event["status"] == "ok":
                row["bumped"] = sorted(set(entry["resources"]))
                for key in row["bumped"]:
                    self.versions[key] = self.versions.get(key, 0) + 1
        elif entry["stamp"] == self._stamp(entry["resources"]):
            row["stored"] = True
        else:
            del self.entries[slot]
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
