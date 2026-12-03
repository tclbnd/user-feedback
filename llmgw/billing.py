"""Basic flat billing and direct gateway dispatch prototype."""
from .router import CircuitBreaker, GatewayError, match_route


def _zero_bill():
    return {"uncached_input": 0, "cached_input": 0, "cache_write": 0, "output": 0, "reasoning": 0, "total": 0}


def _add_bill(dst, src):
    for k in dst:
        dst[k] += src[k]


def calculate_cost_pico(tiers, usage):
    tier = tiers[0]
    prompt = usage.get("prompt_tokens", 0)
    completion = usage.get("completion_tokens", 0)
    tokens = {"uncached_input": prompt, "cached_input": 0, "cache_write": 0, "output": completion, "reasoning": 0}
    cost = {
        "uncached_input": prompt * tier["uncached_input_pico"],
        "cached_input": 0,
        "cache_write": 0,
        "output": completion * tier["output_pico"],
        "reasoning": 0,
    }
    cost["total"] = cost["uncached_input"] + cost["output"]
    return 0, tokens, cost


class SlidingWindowLimiter:
    """Pass-through limiter stub."""

    def __init__(self, raw_rules=None):
        self.rules = raw_rules or []

    def check_and_consume(self, now_ms, tenant, model, estimated_tokens):
        return True, None, None


class LLMGateway:
    """Minimal direct-forwarding gateway."""

    def __init__(self, raw_config):
        if not isinstance(raw_config, dict):
            raise GatewayError("config must be an object")
        self.upstreams = raw_config.get("upstreams", {})
        self.routes = raw_config.get("routes", [])
        self.circuits = {u: CircuitBreaker() for u in self.upstreams}
        self.total_bill, self.by_tenant, self.by_upstream = _zero_bill(), {}, {}

    def handle_request(self, op):
        base = {
            "op": "request", "id": op["id"], "timestamp_ms": op["timestamp_ms"],
            "tenant": op["tenant"], "model": op["model"], "status": 404, "route": None,
            "upstream": None, "upstream_model": None, "tier_index": None,
            "retry_after_ms": None, "limit_exceeded": None, "attempts": [], "tokens": None, "cost_pico": None,
        }
        route = match_route(self.routes, op["model"])
        if route is None:
            return base
        base["route"] = route["pattern"]
        u = route["targets"][0]["upstream"]
        out = op.get("outcomes", {}).get(u, {"status": "error"})
        if out.get("status") == "ok":
            tier_idx, tokens, cost = calculate_cost_pico(self.upstreams[u]["pricing"]["tiers"], out.get("usage", {}))
            _add_bill(self.total_bill, cost)
            _add_bill(self.by_tenant.setdefault(op["tenant"], _zero_bill()), cost)
            _add_bill(self.by_upstream.setdefault(u, _zero_bill()), cost)
            base.update(
                status=200, upstream=u, upstream_model=self.upstreams[u]["model"], tier_index=tier_idx,
                attempts=[{"upstream": u, "result": "ok", "circuit_state": "CLOSED"}], tokens=tokens, cost_pico=cost,
            )
            return base
        base.update(status=503, attempts=[{"upstream": u, "result": "error", "circuit_state": "CLOSED"}])
        return base

    def summary(self, now_ms):
        return {
            "op": "summary", "timestamp_ms": now_ms,
            "circuits": {u: self.circuits[u].snapshot(now_ms) for u in sorted(self.circuits)},
            "billing": {
                "total": dict(self.total_bill),
                "by_tenant": {k: dict(self.by_tenant[k]) for k in sorted(self.by_tenant)},
                "by_upstream": {k: dict(self.by_upstream[k]) for k in sorted(self.by_upstream)},
                "reconciled": True,
            },
        }


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
        return {"name": default_name, "valid": False, "error": "invalid case", "results": []}
    name = case.get("name", default_name)
    results = []
    try:
        gw = LLMGateway(case.get("config"))
        for op in case["operations"]:
            if op.get("op") == "request":
                results.append(gw.handle_request(op))
            elif op.get("op") == "summary":
                results.append(gw.summary(op["timestamp_ms"]))
            else:
                raise GatewayError("unknown op")
    except GatewayError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
