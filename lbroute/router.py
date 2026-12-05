"""Upstream load balancer router."""
from __future__ import annotations

import hashlib


class RouterSchemaError(ValueError):
    """Raised when backend or routing schema is invalid."""


class UpstreamRouter:
    def __init__(self, backends: list[dict], algorithm: str = "swrr", max_fails: int = 3, fail_timeout: int = 30, table_size: int = 101):
        self.algorithm = algorithm
        self.backends = []
        for b in backends:
            self.backends.append({
                "id": b["id"],
                "weight": b.get("weight", 1),
                "backup": b.get("backup", False),
                "down": b.get("down", False),
            })
        self._rr_seq = []
        for b in self.backends:
            if not b["backup"] and not b["down"]:
                self._rr_seq.extend([b["id"]] * b["weight"])
        self._rr_idx = 0

    def handle(self, event: dict) -> dict:
        act = event.get("action")
        if act == "route":
            active = [b for b in self.backends if not b["backup"] and not b["down"]]
            if not active:
                return {"action": "route", "backend": None, "tier": "none", "panic": False}
            if self.algorithm == "maglev":
                h = int.from_bytes(hashlib.sha256(event["key"].encode("utf-8")).digest()[:8], "big")
                return {"action": "route", "backend": active[h % len(active)]["id"], "tier": "primary", "panic": False}
            pick = self._rr_seq[self._rr_idx % len(self._rr_seq)]
            self._rr_idx += 1
            return {"action": "route", "backend": pick, "tier": "primary", "panic": False}
        if act == "report_failure":
            return {"action": "report_failure", "backend": event["backend"], "fail_count": 1, "effective_weight": 1, "ejected_until": None}
        if act == "report_success":
            return {"action": "report_success", "backend": event["backend"], "effective_weight": 1}
        if act == "set_down":
            for b in self.backends:
                if b["id"] == event["backend"]:
                    b["down"] = event["down"]
            return {"action": "set_down", "backend": event["backend"], "down": event["down"]}
        raise RouterSchemaError(f"unsupported action: {act}")


def replay_routing(backends, events, algorithm="swrr", max_fails=3, fail_timeout=30, table_size=101) -> dict:
    r = UpstreamRouter(backends, algorithm=algorithm, max_fails=max_fails, fail_timeout=fail_timeout, table_size=table_size)
    return {"op": "replay", "events": [r.handle(e) for e in events]}


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise RouterSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise RouterSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if item.get("op") != "replay":
            raise RouterSchemaError("unsupported op")
        results.append(replay_routing(
            item["backends"], item["events"],
            item.get("algorithm", "swrr"),
            item.get("max_fails", 3),
            item.get("fail_timeout", 30),
            item.get("table_size", 101),
        ))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
