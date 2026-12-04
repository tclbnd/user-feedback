"""Multi-agent token and cost budget ledger.

The ledger implements a tenant -> workflow -> step style budget tree. Every
reservation is checked against, and charged to, its complete ancestor chain.
All money is kept in integer microusd and token costs are rounded up with
integer arithmetic so no floating point error can enter the ledger.
"""
from __future__ import annotations

BPS_DENOMINATOR = 10000
MAX_BURST_BPS = 5000


class BudgetSchemaError(ValueError):
    """Raised when model pricing, tree topology, or event schema is invalid."""


def _is_strict_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonnegative_int(value, field: str, allow_none: bool = False):
    """Validate a non-negative strict integer, optionally allowing None."""
    if value is None and allow_none:
        return None
    if not _is_strict_int(value) or value < 0:
        raise BudgetSchemaError(f"{field} must be a non-negative integer")
    return value


def _nonempty_string(value, field: str) -> str:
    if not isinstance(value, str) or value == "":
        raise BudgetSchemaError(f"{field} must be a non-empty string")
    return value


def _validate_pricing(model_pricing, field: str = "pricing") -> dict:
    if not isinstance(model_pricing, dict):
        raise BudgetSchemaError(f"{field} must be an object")
    for key in ("input_rate", "output_rate"):
        if key not in model_pricing:
            raise BudgetSchemaError(f"{field}.{key} is required")
        _nonnegative_int(model_pricing[key], f"{field}.{key}")
    if "cached_input_rate" in model_pricing:
        _nonnegative_int(model_pricing["cached_input_rate"], f"{field}.cached_input_rate")
    return model_pricing


def compute_usage(
    model_pricing: dict,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
) -> tuple[int, int]:
    """Compute exact ``(total_tokens, cost_microusd)`` for one model call.

    Cached input tokens are a subset of ``input_tokens`` and therefore are not
    added to the total token count a second time. The cost numerator is
    rounded up to the next whole microusd using integer-only arithmetic.
    """
    _validate_pricing(model_pricing)
    input_tokens = _nonnegative_int(input_tokens, "input_tokens")
    output_tokens = _nonnegative_int(output_tokens, "output_tokens")
    cached_input_tokens = _nonnegative_int(
        cached_input_tokens, "cached_input_tokens"
    )
    if cached_input_tokens > input_tokens:
        raise BudgetSchemaError("cached_input_tokens may not exceed input_tokens")

    total_tokens = input_tokens + output_tokens
    input_rate = model_pricing["input_rate"]
    cached_rate = model_pricing.get("cached_input_rate", input_rate)
    output_rate = model_pricing["output_rate"]

    uncached_input = input_tokens - cached_input_tokens
    numerator = (
        uncached_input * input_rate
        + cached_input_tokens * cached_rate
        + output_tokens * output_rate
    )
    cost_microusd = 0 if numerator == 0 else (numerator + 999) // 1000
    return total_tokens, cost_microusd


def _validate_models(models) -> dict:
    if not isinstance(models, dict) or not models:
        raise BudgetSchemaError("models must be a non-empty object")
    normalized = {}
    for model_id, pricing in models.items():
        _validate_pricing(pricing, f"models[{model_id!r}]")
        item = dict(pricing)
        item.setdefault("cached_input_rate", item["input_rate"])
        normalized[model_id] = item
    return normalized


def _validate_nodes(nodes) -> dict:
    if not isinstance(nodes, list) or not nodes:
        raise BudgetSchemaError("nodes must be a non-empty list")

    raw = []
    ids = set()
    for index, item in enumerate(nodes):
        if not isinstance(item, dict):
            raise BudgetSchemaError(f"nodes[{index}] must be an object")
        node_id = item.get("id")
        if (
            not isinstance(node_id, str)
            or node_id == ""
            or any(ch.isspace() for ch in node_id)
        ):
            raise BudgetSchemaError(
                f"nodes[{index}].id must be a non-empty string without whitespace"
            )
        if node_id in ids:
            raise BudgetSchemaError(f"duplicate node id: {node_id}")
        ids.add(node_id)

        parent_id = item.get("parent_id")
        if "parent_id" not in item:
            raise BudgetSchemaError(f"nodes[{index}].parent_id is required")
        if parent_id is not None and not isinstance(parent_id, str):
            raise BudgetSchemaError(f"nodes[{index}].parent_id must be null or string")

        token_limit = _nonnegative_int(
            item.get("token_limit"), f"nodes[{index}].token_limit", allow_none=True
        )
        cost_limit = _nonnegative_int(
            item.get("cost_limit"), f"nodes[{index}].cost_limit", allow_none=True
        )
        burst_ratio = item.get("burst_ratio_bps", 0)
        if (
            not _is_strict_int(burst_ratio)
            or burst_ratio < 0
            or burst_ratio > MAX_BURST_BPS
        ):
            raise BudgetSchemaError(
                f"nodes[{index}].burst_ratio_bps must be an integer in 0..5000"
            )
        raw.append(
            {
                "id": node_id,
                "parent_id": parent_id,
                "token_limit": token_limit,
                "cost_limit": cost_limit,
                "burst_ratio_bps": burst_ratio,
            }
        )

    parents = {item["id"]: item["parent_id"] for item in raw}
    for node_id, parent_id in parents.items():
        if parent_id is not None and parent_id not in ids:
            raise BudgetSchemaError(
                f"node {node_id!r} references unknown parent {parent_id!r}"
            )

    # Reject self cycles and cycles of any length.
    for start in parents:
        seen = set()
        current = start
        while current is not None:
            if current in seen:
                raise BudgetSchemaError("nodes contain a parent cycle")
            seen.add(current)
            current = parents[current]

    normalized = {}
    for item in raw:
        normalized[item["id"]] = {
            **item,
            "reserved_tokens": 0,
            "spent_tokens": 0,
            "reserved_cost": 0,
            "spent_cost": 0,
        }
    return normalized


def _effective_limit(node: dict, kind: str, allow_burst: bool):
    """Return the ``tokens`` or ``cost`` ceiling for one node."""
    limit = node[f"{kind}_limit"]
    if limit is None:
        return None
    if allow_burst:
        return limit + (limit * node["burst_ratio_bps"]) // BPS_DENOMINATOR
    return limit


class BudgetLedger:
    """Hierarchical budget ledger with atomic ancestor reservations."""

    def __init__(self, models: dict, nodes: list[dict]):
        self.models = _validate_models(models)
        self.nodes = _validate_nodes(nodes)
        self.reservations = {}
        self.idempotency = {}

    # ------------------------------------------------------------------ utils
    def _chain(self, node_id: str) -> list[str]:
        """Return ``node -> parent -> ... -> root``."""
        chain = []
        current = node_id
        while current is not None:
            chain.append(current)
            current = self.nodes[current]["parent_id"]
        return chain

    def _fingerprint(self, event: dict, node_id: str, model: str) -> tuple:
        return (
            node_id,
            model,
            event["est_input_tokens"],
            event.get("est_cached_input_tokens", 0),
            event["est_output_tokens"],
            event.get("allow_burst", False),
        )

    def _reserve(self, event: dict) -> dict:
        res_id = _nonempty_string(event.get("res_id"), "res_id")
        node_id = event.get("node_id")
        if not isinstance(node_id, str) or node_id not in self.nodes:
            raise BudgetSchemaError("unknown node_id")
        model = event.get("model")
        if not isinstance(model, str) or model not in self.models:
            raise BudgetSchemaError("unknown model")

        est_input = _nonnegative_int(
            event.get("est_input_tokens"), "est_input_tokens"
        )
        est_output = _nonnegative_int(
            event.get("est_output_tokens"), "est_output_tokens"
        )
        est_cached = _nonnegative_int(
            event.get("est_cached_input_tokens", 0), "est_cached_input_tokens"
        )
        if est_cached > est_input:
            raise BudgetSchemaError(
                "est_cached_input_tokens may not exceed est_input_tokens"
            )
        allow_burst = event.get("allow_burst", False)
        if not isinstance(allow_burst, bool):
            raise BudgetSchemaError("allow_burst must be a boolean")

        idempotency_key = event.get("idempotency_key")
        if idempotency_key is not None:
            idempotency_key = _nonempty_string(idempotency_key, "idempotency_key")

        fingerprint = self._fingerprint(event, node_id, model)

        # Idempotent retries never touch the ledger. Only successful reserves
        # are recorded in the idempotency map, so failed ones stay retryable.
        if idempotency_key is not None and idempotency_key in self.idempotency:
            original = self.reservations[self.idempotency[idempotency_key]]
            if original["fingerprint"] == fingerprint:
                return {
                    "ok": True,
                    "res_id": original["res_id"],
                    "reserved_tokens": original["tokens"],
                    "reserved_cost": original["cost"],
                    "idempotent_replay": True,
                }
            return {"ok": False, "error": "IDEMPOTENCY_CONFLICT"}

        if res_id in self.reservations:
            raise BudgetSchemaError(f"duplicate res_id: {res_id}")

        need_tokens, need_cost = compute_usage(
            self.models[model], est_input, est_output, est_cached
        )

        # Pre-check the complete ancestor chain without mutating anything.
        for ancestor_id in self._chain(node_id):
            node = self.nodes[ancestor_id]
            token_limit = _effective_limit(node, "token", allow_burst)
            cost_limit = _effective_limit(node, "cost", allow_burst)
            if (
                token_limit is not None
                and node["reserved_tokens"]
                + node["spent_tokens"]
                + need_tokens
                > token_limit
            ):
                return {
                    "ok": False,
                    "error": "TOKEN_LIMIT_EXCEEDED",
                    "blocked_node": ancestor_id,
                }
            if (
                cost_limit is not None
                and node["reserved_cost"] + node["spent_cost"] + need_cost
                > cost_limit
            ):
                return {
                    "ok": False,
                    "error": "COST_LIMIT_EXCEEDED",
                    "blocked_node": ancestor_id,
                }

        # Atomic charge across the entire chain.
        for ancestor_id in self._chain(node_id):
            node = self.nodes[ancestor_id]
            node["reserved_tokens"] += need_tokens
            node["reserved_cost"] += need_cost

        self.reservations[res_id] = {
            "res_id": res_id,
            "node_id": node_id,
            "model": model,
            "tokens": need_tokens,
            "cost": need_cost,
            "status": "reserved",
            "fingerprint": fingerprint,
        }
        if idempotency_key is not None:
            self.idempotency[idempotency_key] = res_id

        return {
            "ok": True,
            "res_id": res_id,
            "reserved_tokens": need_tokens,
            "reserved_cost": need_cost,
            "idempotent_replay": False,
        }

    def _settle(self, event: dict) -> dict:
        res_id = _nonempty_string(event.get("res_id"), "res_id")

        rec = self.reservations.get(res_id)
        if rec is None:
            return {"ok": False, "error": "UNKNOWN_RESERVATION"}
        if rec["status"] != "reserved":
            return {"ok": False, "error": "INVALID_STATE"}

        actual_input = _nonnegative_int(
            event.get("actual_input_tokens"), "actual_input_tokens"
        )
        actual_output = _nonnegative_int(
            event.get("actual_output_tokens"), "actual_output_tokens"
        )
        actual_cached = _nonnegative_int(
            event.get("actual_cached_input_tokens", 0),
            "actual_cached_input_tokens",
        )
        if actual_cached > actual_input:
            raise BudgetSchemaError(
                "actual_cached_input_tokens may not exceed actual_input_tokens"
            )

        actual_tokens, actual_cost = compute_usage(
            self.models[rec["model"]], actual_input, actual_output, actual_cached
        )

        chain = self._chain(rec["node_id"])
        for ancestor_id in chain:
            node = self.nodes[ancestor_id]
            node["reserved_tokens"] -= rec["tokens"]
            node["reserved_cost"] -= rec["cost"]
            node["spent_tokens"] += actual_tokens
            node["spent_cost"] += actual_cost

        rec["status"] = "settled"

        overrun_nodes = []
        for ancestor_id in chain:
            node = self.nodes[ancestor_id]
            token_limit = node["token_limit"]
            cost_limit = node["cost_limit"]
            token_over = (
                token_limit is not None
                and node["reserved_tokens"] + node["spent_tokens"] > token_limit
            )
            cost_over = (
                cost_limit is not None
                and node["reserved_cost"] + node["spent_cost"] > cost_limit
            )
            if token_over or cost_over:
                overrun_nodes.append(ancestor_id)

        return {
            "ok": True,
            "res_id": res_id,
            "actual_tokens": actual_tokens,
            "actual_cost": actual_cost,
            "refund_tokens": max(0, rec["tokens"] - actual_tokens),
            "extra_tokens": max(0, actual_tokens - rec["tokens"]),
            "refund_cost": max(0, rec["cost"] - actual_cost),
            "extra_cost": max(0, actual_cost - rec["cost"]),
            "overrun_nodes": overrun_nodes,
        }

    def _release(self, event: dict) -> dict:
        res_id = _nonempty_string(event.get("res_id"), "res_id")
        rec = self.reservations.get(res_id)
        if rec is None:
            return {"ok": False, "error": "UNKNOWN_RESERVATION"}
        if rec["status"] == "settled":
            return {"ok": False, "error": "INVALID_STATE"}
        if rec["status"] == "released":
            return {
                "ok": True,
                "res_id": res_id,
                "released_tokens": 0,
                "released_cost": 0,
                "already_released": True,
            }

        for ancestor_id in self._chain(rec["node_id"]):
            node = self.nodes[ancestor_id]
            node["reserved_tokens"] -= rec["tokens"]
            node["reserved_cost"] -= rec["cost"]
        rec["status"] = "released"

        return {
            "ok": True,
            "res_id": res_id,
            "released_tokens": rec["tokens"],
            "released_cost": rec["cost"],
            "already_released": False,
        }

    def _snapshot(self) -> dict:
        output = {}
        for node_id in sorted(self.nodes):
            node = self.nodes[node_id]
            token_limit = node["token_limit"]
            cost_limit = node["cost_limit"]
            used_tokens = node["reserved_tokens"] + node["spent_tokens"]
            used_cost = node["reserved_cost"] + node["spent_cost"]
            output[node_id] = {
                "reserved_tokens": node["reserved_tokens"],
                "spent_tokens": node["spent_tokens"],
                "reserved_cost": node["reserved_cost"],
                "spent_cost": node["spent_cost"],
                "remaining_tokens": (
                    None
                    if token_limit is None
                    else max(0, token_limit - used_tokens)
                ),
                "remaining_cost": (
                    None if cost_limit is None else max(0, cost_limit - used_cost)
                ),
                "overrun_tokens": (
                    0 if token_limit is None else max(0, used_tokens - token_limit)
                ),
                "overrun_cost": (
                    0 if cost_limit is None else max(0, used_cost - cost_limit)
                ),
            }
        return {"nodes": output}

    def handle(self, event: dict) -> dict:
        if not isinstance(event, dict):
            raise BudgetSchemaError("event must be an object")
        action = event.get("action")
        if action == "reserve":
            return self._reserve(event)
        if action == "settle":
            return self._settle(event)
        if action == "release":
            return self._release(event)
        if action == "snapshot":
            return self._snapshot()
        raise BudgetSchemaError(f"unsupported action: {action}")


def replay_budget(models: dict, nodes: list[dict], events: list[dict]) -> dict:
    if not isinstance(events, list):
        raise BudgetSchemaError("events must be a list")
    ledger = BudgetLedger(models, nodes)
    return {"op": "replay", "events": [ledger.handle(event) for event in events]}


def evaluate_case(payload: dict) -> dict:
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("name"), str)
        or not payload["name"].strip()
    ):
        raise BudgetSchemaError("invalid case name")
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise BudgetSchemaError("operations must be a non-empty list")

    results = []
    for item in operations:
        if not isinstance(item, dict) or item.get("op") != "replay":
            raise BudgetSchemaError("unsupported op")
        if not all(key in item for key in ("models", "nodes", "events")):
            raise BudgetSchemaError("replay operation is missing fields")
        results.append(replay_budget(item["models"], item["nodes"], item["events"]))
    return {
        "name": payload["name"],
        "valid": True,
        "results": results,
        "error": None,
    }
