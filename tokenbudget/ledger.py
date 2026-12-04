"""Multi-agent token and cost budget ledger."""
from __future__ import annotations


class BudgetSchemaError(ValueError):
    """Raised when model pricing, tree topology, or event schema is invalid."""


def compute_usage(model_pricing: dict, input_tokens: int, output_tokens: int, cached_input_tokens: int = 0) -> tuple[int, int]:
    total = input_tokens + output_tokens + cached_input_tokens
    cost = int((input_tokens * model_pricing["input_rate"] + output_tokens * model_pricing["output_rate"]) / 1000)
    return total, cost


class BudgetLedger:
    def __init__(self, models: dict, nodes: list[dict]):
        self.models = models
        self.nodes = {n["id"]: {**n, "reserved_tokens": 0, "spent_tokens": 0, "reserved_cost": 0, "spent_cost": 0} for n in nodes}
        self.reservations = {}

    def handle(self, event: dict) -> dict:
        act = event.get("action")
        if act == "reserve":
            node = self.nodes[event["node_id"]]
            tok, cost = compute_usage(
                self.models[event["model"]],
                event["est_input_tokens"],
                event["est_output_tokens"],
                event.get("est_cached_input_tokens", 0),
            )
            node["reserved_tokens"] += tok
            node["reserved_cost"] += cost
            self.reservations[event["res_id"]] = {"node_id": event["node_id"], "tokens": tok, "cost": cost, "status": "reserved"}
            return {"ok": True, "res_id": event["res_id"], "reserved_tokens": tok, "reserved_cost": cost, "idempotent_replay": False}
        if act == "settle":
            rec = self.reservations.get(event["res_id"])
            if not rec:
                return {"ok": False, "error": "UNKNOWN_RESERVATION"}
            node = self.nodes[rec["node_id"]]
            node["reserved_tokens"] -= rec["tokens"]
            node["reserved_cost"] -= rec["cost"]
            node["spent_tokens"] += rec["tokens"]
            node["spent_cost"] += rec["cost"]
            rec["status"] = "settled"
            return {"ok": True, "res_id": event["res_id"], "actual_tokens": rec["tokens"], "actual_cost": rec["cost"], "refund_tokens": 0, "extra_tokens": 0, "refund_cost": 0, "extra_cost": 0, "overrun_nodes": []}
        if act == "release":
            rec = self.reservations.get(event["res_id"])
            if not rec:
                return {"ok": False, "error": "UNKNOWN_RESERVATION"}
            node = self.nodes[rec["node_id"]]
            node["reserved_tokens"] -= rec["tokens"]
            node["reserved_cost"] -= rec["cost"]
            rec["status"] = "released"
            return {"ok": True, "res_id": event["res_id"], "released_tokens": rec["tokens"], "released_cost": rec["cost"], "already_released": False}
        if act == "snapshot":
            out = {}
            for nid in sorted(self.nodes):
                n = self.nodes[nid]
                tl, cl = n.get("token_limit"), n.get("cost_limit")
                out[nid] = {
                    "reserved_tokens": n["reserved_tokens"],
                    "spent_tokens": n["spent_tokens"],
                    "reserved_cost": n["reserved_cost"],
                    "spent_cost": n["spent_cost"],
                    "remaining_tokens": None if tl is None else max(0, tl - n["reserved_tokens"] - n["spent_tokens"]),
                    "remaining_cost": None if cl is None else max(0, cl - n["reserved_cost"] - n["spent_cost"]),
                    "overrun_tokens": 0,
                    "overrun_cost": 0,
                }
            return {"nodes": out}
        raise BudgetSchemaError(f"unsupported action: {act}")


def replay_budget(models: dict, nodes: list[dict], events: list[dict]) -> dict:
    ledger = BudgetLedger(models, nodes)
    return {"op": "replay", "events": [ledger.handle(e) for e in events]}


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise BudgetSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise BudgetSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if item.get("op") != "replay":
            raise BudgetSchemaError("unsupported op")
        results.append(replay_budget(item["models"], item["nodes"], item["events"]))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
