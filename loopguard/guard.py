"""Replay a sequence of tool calls and count their usage."""
import hashlib
import json


class GuardError(ValueError):
    """Invalid call document."""


def canonical(value):
    return json.dumps(value, separators=(",", ":"))


def input_hash(obj):
    data = canonical(obj).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


class Guard:
    def __init__(self, cfg):
        self.cfg = cfg
        self.readonly = set(cfg.get("readonly_tools", []))
        self.terminal = set(cfg.get("terminal_tools", ["final_answer"]))
        self.calls_used = 0
        self.tokens_used = 0
        self.cache_hits = 0
        self.denied = 0
        self.cache = set()

    def decide(self, call):
        name = call["name"]
        tokens = call["tokens"]
        if name in self.terminal:
            return "ALLOW", None
        if tokens > self.cfg["max_step_tokens"]:
            return "DENY", "STEP_TOKENS_EXCEEDED"

        key = (name, call["hash"])
        if key in self.cache:
            self.cache_hits += 1
            return "CACHED", None
        if name in self.readonly:
            self.cache.add(key)

        self.calls_used += 1
        self.tokens_used += tokens
        return "ALLOW", None

    def step(self, call):
        decision, code = self.decide(call)
        if decision == "DENY":
            self.denied += 1
        return {
            "id": call["id"],
            "name": call["name"],
            "decision": decision,
            "code": code,
            "input_hash": call["hash"],
            "calls_used": self.calls_used,
            "tokens_used": self.tokens_used,
        }

    def summary(self):
        return {
            "locked": False,
            "lock_code": None,
            "calls_used": self.calls_used,
            "tokens_used": self.tokens_used,
            "cache_hits": self.cache_hits,
            "denied": self.denied,
        }


def evaluate_case(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise GuardError("expected a named case")
    calls = doc.get("calls")
    if not isinstance(calls, list) or not calls:
        raise GuardError("expected a non-empty calls list")

    guard = Guard(doc["config"])
    results = []
    for call in calls:
        signature = input_hash(call["input"])
        results.append(guard.step(dict(call, hash=signature)))
    return {
        "name": doc["name"],
        "valid": True,
        "error": None,
        "results": results,
        "summary": guard.summary(),
    }
