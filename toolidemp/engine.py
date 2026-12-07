"""Replay agent tool-call events through a result cache.

Semantics follow the Idempotency-Key header draft
(draft-ietf-httpapi-idempotency-key-header): a mutating call is keyed by
``tenant`` + Idempotency-Key, a fingerprint mismatch is a hard rejection and a
retry while the original is still in flight is a concurrent conflict. Read
entries are keyed by a JCS-style fingerprint (RFC 8785) of the tool and the
arguments with the configured top-level volatile fields removed.
"""
import hashlib
import json
import math
from collections import OrderedDict

DEFAULT_VOLATILE_FIELDS = ("trace_id",)
TERMINAL_STATUSES = ("ok", "rejected", "transient_error")
_TOP_KEYS = ("name", "max_entries", "volatile_fields", "tools", "events")
_BEGIN_KEYS = ("op", "id", "at", "tenant", "tool", "args", "resources", "key")
_FINISH_KEYS = ("op", "id", "at", "status", "result")


class CaseError(ValueError):
    """Raised when a case file is structurally invalid."""


def fingerprint(tool, args):
    """SHA-256 (lowercase hex) over the JCS text of ``{"tool", "args"}``."""
    text = json.dumps({"tool": tool, "args": args}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _check_numbers(value, path):
    """Reject non-finite numbers and integers outside the double range."""
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        try:
            converted = float(value)
        except OverflowError:
            converted = float("inf")
        if not math.isfinite(converted):
            raise CaseError(f"{path} is outside the double precision range")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise CaseError(f"{path} must be a finite number")
    elif isinstance(value, dict):
        for key in value:
            _check_numbers(value[key], f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_numbers(item, f"{path}[{index}]")


def validate(payload):
    if not isinstance(payload, dict):
        raise CaseError("case must be a JSON object")
    unknown = set(payload) - set(_TOP_KEYS)
    if unknown:
        raise CaseError(f"unknown top-level field(s): {sorted(unknown)}")
    if not isinstance(payload.get("name"), str) or not payload["name"]:
        raise CaseError("name must be a non-empty string")
    if "max_entries" in payload and (not _is_int(payload["max_entries"])
                                     or payload["max_entries"] <= 0):
        raise CaseError("max_entries must be a positive integer")
    volatile = payload.get("volatile_fields", list(DEFAULT_VOLATILE_FIELDS))
    if not isinstance(volatile, list) or not all(isinstance(f, str) for f in volatile):
        raise CaseError("volatile_fields must be an array of strings")
    tools = payload.get("tools")
    if not isinstance(tools, dict) or not tools:
        raise CaseError("tools must be a non-empty object")
    for name, spec in tools.items():
        if not isinstance(spec, dict) or spec.get("mode") not in ("readonly", "mutating"):
            raise CaseError(f"tools.{name}.mode must be readonly or mutating")
        if not _is_int(spec.get("ttl")) or spec["ttl"] <= 0:
            raise CaseError(f"tools.{name}.ttl must be a positive integer")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty list")
    last_at = None
    seen_ids = set()
    for index, event in enumerate(events):
        where = f"events[{index}]"
        if not isinstance(event, dict) or event.get("op") not in ("begin", "finish"):
            raise CaseError(f"{where}.op must be begin or finish")
        unknown = set(event) - set(_BEGIN_KEYS if event["op"] == "begin" else _FINISH_KEYS)
        if unknown:
            raise CaseError(f"{where} has unknown field(s): {sorted(unknown)}")
        if not isinstance(event.get("id"), str) or not event["id"]:
            raise CaseError(f"{where}.id must be a non-empty string")
        if not _is_int(event.get("at")) or event["at"] < 0:
            raise CaseError(f"{where}.at must be a non-negative integer")
        if last_at is not None and event["at"] < last_at:
            raise CaseError(f"{where}.at must be non-decreasing")
        last_at = event["at"]
        if event["op"] == "begin":
            if event["id"] in seen_ids:
                raise CaseError(f"{where}.id must be unique among begin events")
            seen_ids.add(event["id"])
            if event.get("tool") not in tools:
                raise CaseError(f"{where}.tool is not declared")
            if not isinstance(event.get("tenant"), str) or not event["tenant"]:
                raise CaseError(f"{where}.tenant must be a non-empty string")
            if not isinstance(event.get("args"), dict):
                raise CaseError(f"{where}.args must be an object")
            resources = event.get("resources", [])
            if not isinstance(resources, list) or not all(isinstance(r, str) and r for r in resources):
                raise CaseError(f"{where}.resources must be an array of non-empty strings")
            mode = tools[event["tool"]]["mode"]
            has_key = "key" in event and event["key"]
            if mode == "mutating" and not has_key:
                raise CaseError(f"{where}.key is required for mutating tools")
            if mode == "readonly" and has_key:
                raise CaseError(f"{where}.key must not be set for readonly tools")
            _check_numbers(event["args"], f"{where}.args")
        else:
            if event.get("status") not in TERMINAL_STATUSES:
                raise CaseError(f"{where}.status must be one of {TERMINAL_STATUSES}")


class ResultCache:
    def __init__(self, payload):
        self.tools = payload["tools"]
        self.max_entries = payload.get("max_entries", 16)
        self.volatile = tuple(payload.get("volatile_fields", list(DEFAULT_VOLATILE_FIELDS)))
        # slot -> entry; order is LRU, only EXECUTE/REPLAY touches move it.
        self.entries = OrderedDict()
        # call id -> slot for calls that were accepted and not yet finished.
        self.pending = {}
        self.versions = {}

    def stable_args(self, args):
        return {key: value for key, value in args.items() if key not in self.volatile}

    def slot_for(self, event):
        mode = self.tools[event["tool"]]["mode"]
        if mode == "mutating":
            return ("write", event["tenant"], event["key"])
        digest = fingerprint(event["tool"], self.stable_args(event.get("args", {})))
        return ("read", event["tenant"], event["tool"], digest)

    def _drop_expired(self, now):
        """Expired terminal entries stop counting against the capacity."""
        for slot in [slot for slot, entry in self.entries.items()
                     if entry["done"] and now >= entry["expires"]]:
            del self.entries[slot]

    @staticmethod
    def _related(resources, key):
        """Same key, or ancestor/descendant on the '/' hierarchy."""
        for resource in resources:
            if resource == key or resource.startswith(key + "/") or key.startswith(resource + "/"):
                return True
        return False

    def begin(self, event):
        args = event.get("args", {})
        stable = self.stable_args(args)
        row = {"id": event["id"], "op": "begin", "decision": None, "error": None,
               "fingerprint": fingerprint(event["tool"], stable),
               "replay_of": None, "evicted": []}
        self._drop_expired(event["at"])
        slot = self.slot_for(event)
        entry = self.entries.get(slot)
        if entry is not None:
            if entry["fingerprint"] != row["fingerprint"]:
                # Same key, different request payload: the draft says reject.
                row["error"] = "IDEMPOTENCY_FINGERPRINT_MISMATCH"
                return row
            if not entry["done"]:
                # Original call is still being processed; do not run it twice.
                row["error"] = "CONCURRENT_IN_FLIGHT"
                return row
            row["decision"] = "REPLAY"
            row["replay_of"] = entry["id"]
            self.entries.move_to_end(slot)  # REPLAY counts as a use for LRU.
            return row
        if len(self.entries) >= self.max_entries:
            # Only terminal entries are evictable; in-flight calls stay put.
            victim = next((s for s, e in self.entries.items() if e["done"]), None)
            if victim is None:
                row["error"] = "CAPACITY_EXHAUSTED"
                return row
            old = self.entries.pop(victim)
            row["evicted"].append(old["id"])
        self.entries[slot] = {
            "id": event["id"],
            "args": stable,
            "fingerprint": row["fingerprint"],
            "tool": event["tool"],
            "tenant": event["tenant"],
            "resources": list(event.get("resources", [])),
            "done": False,
            "expires": None,
            "invalid": False,
        }
        self.pending[event["id"]] = slot
        row["decision"] = "EXECUTE"
        return row

    def finish(self, event):
        row = {"id": event["id"], "op": "finish", "error": None,
               "stored": False, "bumped": []}
        slot = self.pending.pop(event["id"], None)
        if slot is None or slot not in self.entries:
            row["error"] = "UNKNOWN_CALL"
            return row
        entry = self.entries[slot]
        spec = self.tools[entry["tool"]]
        status = event.get("status")
        entry["done"] = True
        entry["expires"] = event["at"] + spec["ttl"]
        if status == "transient_error":
            # Transient failures free the slot so the same key can retry.
            del self.entries[slot]
            return row
        if entry["invalid"]:
            # A relevant write landed while this read was in flight; the
            # snapshot is stale, so the finished read is not replayable.
            del self.entries[slot]
            return row
        row["stored"] = True
        if spec["mode"] == "mutating":
            if status == "ok":
                bumped = set(entry["resources"])
                for key in bumped:
                    self.versions[key] = self.versions.get(key, 0) + 1
                row["bumped"] = sorted(bumped)
                self._invalidate_reads(event["at"], bumped)
            # A deterministic business rejection stays stored for replay,
            # but it did not write anything and bumps no versions.
        return row

    def _invalidate_reads(self, now, written_keys):
        for slot, entry in list(self.entries.items()):
            if slot[0] != "read" or not any(self._related(entry["resources"], key)
                                            for key in written_keys):
                continue
            if entry["done"]:
                if now >= entry["expires"]:
                    continue
                del self.entries[slot]  # Stale terminal read result.
            else:
                entry["invalid"] = True  # In-flight read kept until it finishes.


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
    return {"name": payload["name"], "valid": True, "error": None,
            "events": rows, "versions": versions}
