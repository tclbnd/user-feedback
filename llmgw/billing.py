"""Sliding-window rate limiting, integer pico-USD tiered billing, and gateway orchestration."""
from __future__ import annotations

from .router import CircuitBreaker, GatewayError, is_plain_int, match_route

BILL_KEYS = ("uncached_input", "cached_input", "cache_write", "output", "reasoning")
RATE_KEYS = tuple(key + "_pico" for key in BILL_KEYS)


def _zero_bill():
    return {"uncached_input": 0, "cached_input": 0, "cache_write": 0, "output": 0, "reasoning": 0, "total": 0}


def _add_bill(dst, src):
    for key in dst:
        dst[key] += src[key]


def _valid_pattern(pattern):
    if not isinstance(pattern, str) or not pattern:
        return False
    if pattern == "*":
        return True
    if pattern.count("*") > 0:
        # Only a single trailing wildcard is legal; internal/leading stars are rejected.
        return pattern.endswith("*") and pattern.count("*") == 1
    return True


def _require_nonempty_str(value, field):
    if not isinstance(value, str) or not value:
        raise GatewayError(field + " must be a non-empty string")
    return value


def _require_int(value, field, minimum=0):
    if not is_plain_int(value):
        raise GatewayError(field + " must be an integer")
    if value < minimum:
        raise GatewayError(field + " must be >= " + str(minimum))
    return value


def _validate_usage(usage):
    """Validate an ok outcome's usage payload and return the five token dimensions."""
    if not isinstance(usage, dict):
        raise GatewayError("ok outcome requires a usage object")
    prompt = _require_int(usage.get("prompt_tokens"), "usage.prompt_tokens")
    completion = _require_int(usage.get("completion_tokens"), "usage.completion_tokens")
    cached = _require_int(usage.get("cached_input_tokens", 0), "usage.cached_input_tokens")
    cache_write = _require_int(usage.get("cache_write_tokens", 0), "usage.cache_write_tokens")
    reasoning = _require_int(usage.get("reasoning_tokens", 0), "usage.reasoning_tokens")
    if cached + cache_write > prompt:
        raise GatewayError("cached_input_tokens + cache_write_tokens must not exceed prompt_tokens")
    if reasoning > completion:
        raise GatewayError("reasoning_tokens must not exceed completion_tokens")
    return {
        "uncached_input": prompt - cached - cache_write,
        "cached_input": cached,
        "cache_write": cache_write,
        "output": completion - reasoning,
        "reasoning": reasoning,
    }


def calculate_cost_pico(tiers, usage):
    """Split usage into five dimensions and price it with pure-integer pico-USD math."""
    if not isinstance(tiers, list) or not tiers:
        raise GatewayError("pricing tiers must be a non-empty list")
    tokens = _validate_usage(usage)
    prompt = usage["prompt_tokens"]

    tier_index = None
    tier = None
    for index, candidate in enumerate(tiers):
        cap = candidate["up_to_prompt_tokens"]
        if cap is None or prompt <= cap:
            tier_index = index
            tier = candidate
            break
    if tier is None:  # Defensive: config validation guarantees a final null-cap tier.
        raise GatewayError("no pricing tier covers prompt_tokens=" + str(prompt))

    cost = {key: tokens[key] * tier[key + "_pico"] for key in BILL_KEYS}
    cost["total"] = sum(cost[key] for key in BILL_KEYS)
    return tier_index, tokens, cost


class SlidingWindowLimiter:
    """Per (tenant, model) sliding-window RPM/TPM limiter."""

    def __init__(self, raw_rules=None):
        self.rules = raw_rules or []
        # Concrete (tenant, model) -> [(ts, estimated_tokens), ...]
        self.windows = {}

    def _match_rule(self, tenant, model):
        best = None
        best_key = None
        for rule in self.rules:
            rule_tenant = rule["tenant"]
            if rule_tenant == tenant:
                tenant_exact = 1
            elif rule_tenant == "*":
                tenant_exact = 0
            else:
                continue
            rule_model = rule["model"]
            if rule_model == model:
                model_rank, prefix_len = 2, len(model)
            elif rule_model.endswith("*") and model.startswith(rule_model[:-1]):
                model_rank, prefix_len = 1, len(rule_model) - 1
            elif rule_model == "*":
                model_rank, prefix_len = 0, 0
            else:
                continue
            rank = (tenant_exact, model_rank, prefix_len)
            if best_key is None or rank > best_key:
                best_key = rank
                best = rule
        return best

    def check_and_consume(self, now_ms, tenant, model, estimated_tokens):
        """Return (allowed, limit_exceeded, retry_after_ms); rejected events are never stored."""
        rule = self._match_rule(tenant, model)
        if rule is None:
            return True, None, None

        window_ms = rule["window_ms"]
        rpm = rule.get("rpm")
        tpm = rule.get("tpm")
        key = (tenant, model)
        cutoff = now_ms - window_ms
        window = [(ts, tokens) for ts, tokens in self.windows.get(key, ()) if ts > cutoff]

        rpm_breach = rpm is not None and len(window) + 1 > rpm
        current_tokens = sum(tokens for _ts, tokens in window)
        tpm_breach = tpm is not None and current_tokens + estimated_tokens > tpm

        if not (rpm_breach or tpm_breach):
            window.append((now_ms, estimated_tokens))
            self.windows[key] = window
            return True, None, None

        retry_rpm = window[0][0] + window_ms - now_ms if rpm_breach else None
        retry_tpm = None
        if tpm_breach:
            if estimated_tokens > tpm:
                retry_tpm = window_ms
            else:
                remaining = current_tokens
                last_dropped_ts = None
                for entry in window:  # chronological drop until the new request fits
                    if remaining + estimated_tokens <= tpm:
                        break
                    last_dropped_ts = entry[0]
                    remaining -= entry[1]
                retry_tpm = last_dropped_ts + window_ms - now_ms

        if rpm_breach and tpm_breach:
            limit_exceeded, retry_after = "rpm+tpm", max(retry_rpm, retry_tpm)
        elif rpm_breach:
            limit_exceeded, retry_after = "rpm", retry_rpm
        else:
            limit_exceeded, retry_after = "tpm", retry_tpm
        # Stale entries are pruned regardless; the rejected request itself is not added.
        self.windows[key] = window
        return False, limit_exceeded, retry_after


def _validate_circuit_breaker(raw):
    cfg = {}
    if raw is None:
        return cfg
    if not isinstance(raw, dict):
        raise GatewayError("circuit_breaker must be an object")
    for field in ("window_ms", "min_samples", "consecutive_failures", "cooldown_ms", "half_open_max_probes"):
        if field in raw:
            cfg[field] = _require_int(raw[field], "circuit_breaker." + field, minimum=1)
    if "error_threshold" in raw:
        threshold = raw["error_threshold"]
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise GatewayError("circuit_breaker.error_threshold must be a finite number")
        if threshold != threshold or threshold <= 0 or threshold > 1:
            raise GatewayError("circuit_breaker.error_threshold must be in (0, 1]")
        cfg["error_threshold"] = float(threshold)
    return cfg


def _validate_upstreams(raw):
    if not isinstance(raw, dict) or not raw:
        raise GatewayError("config.upstreams must be a non-empty object")
    for name, spec in raw.items():
        _require_nonempty_str(name, "upstream name")
        if not isinstance(spec, dict):
            raise GatewayError("upstream " + name + " must be an object")
        _require_nonempty_str(spec.get("provider"), "upstream." + name + ".provider")
        _require_nonempty_str(spec.get("model"), "upstream." + name + ".model")
        pricing = spec.get("pricing")
        if not isinstance(pricing, dict) or not isinstance(pricing.get("tiers"), list) or not pricing["tiers"]:
            raise GatewayError("upstream." + name + ".pricing.tiers must be a non-empty list")
        previous_cap = 0
        last_index = len(pricing["tiers"]) - 1
        for index, tier in enumerate(pricing["tiers"]):
            if not isinstance(tier, dict):
                raise GatewayError("pricing tier must be an object")
            if "up_to_prompt_tokens" not in tier:
                raise GatewayError("tier.up_to_prompt_tokens is required")
            cap = tier["up_to_prompt_tokens"]
            if index == last_index:
                # Contract: the final tier, and only the final tier, carries a null cap.
                if cap is not None:
                    raise GatewayError("the final pricing tier must have up_to_prompt_tokens: null")
            else:
                if not is_plain_int(cap) or cap < 1:
                    raise GatewayError("up_to_prompt_tokens must be an int >= 1")
                if cap <= previous_cap:
                    raise GatewayError("up_to_prompt_tokens must be strictly increasing")
                previous_cap = cap
            for rate_key in RATE_KEYS:
                if not is_plain_int(tier.get(rate_key)) or tier[rate_key] < 0:
                    raise GatewayError("tier." + rate_key + " must be a non-negative integer")
        spec["_circuit"] = _validate_circuit_breaker(spec.get("circuit_breaker"))


def _validate_routes(raw, upstream_names):
    if not isinstance(raw, list) or not raw:
        raise GatewayError("config.routes must be a non-empty list")
    seen_patterns = set()
    for route in raw:
        if not isinstance(route, dict):
            raise GatewayError("route must be an object")
        pattern = route.get("pattern")
        if not _valid_pattern(pattern):
            raise GatewayError("invalid route pattern: " + repr(pattern))
        if pattern in seen_patterns:
            raise GatewayError("duplicate route pattern: " + pattern)
        seen_patterns.add(pattern)
        targets = route.get("targets")
        if not isinstance(targets, list) or not targets:
            raise GatewayError("route " + pattern + " targets must be a non-empty list")
        seen_targets = set()
        for target in targets:
            if not isinstance(target, dict):
                raise GatewayError("route target must be an object")
            upstream = target.get("upstream")
            if upstream not in upstream_names:
                raise GatewayError("route " + pattern + " references unknown upstream: " + str(upstream))
            if upstream in seen_targets:
                raise GatewayError("duplicate target upstream in route " + pattern + ": " + upstream)
            seen_targets.add(upstream)
            priority = target.get("priority", 0)
            if not is_plain_int(priority) or priority < 0:
                raise GatewayError("target.priority must be an int >= 0")
            target["priority"] = priority
            weight = target.get("weight", 1)
            if not is_plain_int(weight) or weight < 1:
                raise GatewayError("target.weight must be an int >= 1")
            target["weight"] = weight


def _validate_rate_limits(raw):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise GatewayError("config.rate_limits must be a list")
    seen_pairs = set()
    normalized = []
    for rule in raw:
        if not isinstance(rule, dict):
            raise GatewayError("rate limit rule must be an object")
        tenant = rule.get("tenant")
        model = rule.get("model")
        _require_nonempty_str(tenant, "rate_limit.tenant")
        if not _valid_pattern(model):
            raise GatewayError("invalid rate_limit model pattern: " + repr(model))
        pair = (tenant, model)
        if pair in seen_pairs:
            raise GatewayError("duplicate rate limit rule: " + tenant + " / " + model)
        seen_pairs.add(pair)
        window_ms = _require_int(rule.get("window_ms"), "rate_limit.window_ms", minimum=1)
        rpm = rule.get("rpm")
        tpm = rule.get("tpm")
        if rpm is not None and (not is_plain_int(rpm) or rpm < 1):
            raise GatewayError("rate_limit.rpm must be an int >= 1")
        if tpm is not None and (not is_plain_int(tpm) or tpm < 1):
            raise GatewayError("rate_limit.tpm must be an int >= 1")
        if rpm is None and tpm is None:
            raise GatewayError("rate limit rule requires rpm and/or tpm")
        normalized.append({"tenant": tenant, "model": model, "window_ms": window_ms, "rpm": rpm, "tpm": tpm})
    return normalized


def _validate_operations(raw):
    if not isinstance(raw, list) or not raw:
        raise GatewayError("operations must be a non-empty list")
    last_ts = None
    seen_ids = set()
    for op in raw:
        if not isinstance(op, dict):
            raise GatewayError("operation must be an object")
        kind = op.get("op")
        ts = op.get("timestamp_ms")
        if not is_plain_int(ts) or ts < 0:
            raise GatewayError("timestamp_ms must be a non-negative integer")
        if last_ts is not None and ts < last_ts:
            raise GatewayError("operations must have non-decreasing timestamp_ms")
        last_ts = ts
        if kind == "request":
            _require_nonempty_str(op.get("id"), "request.id")
            if op["id"] in seen_ids:
                raise GatewayError("duplicate request id: " + op["id"])
            seen_ids.add(op["id"])
            _require_nonempty_str(op.get("tenant"), "request.tenant")
            _require_nonempty_str(op.get("model"), "request.model")
            _require_int(op.get("estimated_tokens"), "request.estimated_tokens")
            outcomes = op.get("outcomes")
            if not isinstance(outcomes, dict) or not outcomes:
                raise GatewayError("request.outcomes must be a non-empty object")
            for outcome in outcomes.values():
                if not isinstance(outcome, dict):
                    raise GatewayError("outcome must be an object")
                if outcome.get("status") not in ("ok", "error"):
                    raise GatewayError("outcome.status must be 'ok' or 'error'")
                if "error_code" in outcome and not is_plain_int(outcome["error_code"]):
                    raise GatewayError("outcome.error_code must be an integer")
        elif kind != "summary":
            raise GatewayError("unknown op: " + str(kind))


class LLMGateway:
    """Routing + circuit breaking + rate limiting + billing engine."""

    def __init__(self, raw_config):
        if not isinstance(raw_config, dict):
            raise GatewayError("config must be an object")
        self.upstreams = raw_config.get("upstreams")
        _validate_upstreams(self.upstreams)
        self.routes = raw_config.get("routes")
        _validate_routes(self.routes, set(self.upstreams))
        self.rate_limits = _validate_rate_limits(raw_config.get("rate_limits"))

        self.circuits = {name: CircuitBreaker(spec.get("_circuit")) for name, spec in self.upstreams.items()}
        # (route_pattern, priority) -> {"ring": [upstream, ...], "cursor": int}
        self.groups = {}
        for route in self.routes:
            for priority in sorted({target["priority"] for target in route["targets"]}):
                ring = []
                for target in route["targets"]:
                    if target["priority"] == priority:
                        ring.extend([target["upstream"]] * target["weight"])
                self.groups[(route["pattern"], priority)] = {"ring": ring, "cursor": 0}

        self.limiter = SlidingWindowLimiter(self.rate_limits)
        self.total_bill = _zero_bill()
        self.by_tenant = {}
        self.by_upstream = {}

    def _attempt_order(self, route, priority):
        group = self.groups[(route["pattern"], priority)]
        ring = group["ring"]
        start = group["cursor"] % len(ring)
        order = []
        for offset in range(len(ring)):
            upstream = ring[(start + offset) % len(ring)]
            if upstream not in order:
                order.append(upstream)
        group["cursor"] = (group["cursor"] + 1) % len(ring)
        return order

    def handle_request(self, op):
        now = op["timestamp_ms"]
        base = {
            "op": "request", "id": op["id"], "timestamp_ms": now,
            "tenant": op["tenant"], "model": op["model"], "status": 404, "route": None,
            "upstream": None, "upstream_model": None, "tier_index": None,
            "retry_after_ms": None, "limit_exceeded": None, "attempts": [],
            "tokens": None, "cost_pico": None,
        }

        route = match_route(self.routes, op["model"])
        if route is None:
            return base
        base["route"] = route["pattern"]

        allowed, limit_exceeded, retry_after = self.limiter.check_and_consume(
            now, op["tenant"], op["model"], op["estimated_tokens"]
        )
        if not allowed:
            base.update(status=429, limit_exceeded=limit_exceeded, retry_after_ms=retry_after)
            return base

        outcomes = op.get("outcomes", {})
        priorities = sorted({target["priority"] for target in route["targets"]})
        attempts = []
        for priority in priorities:
            order = self._attempt_order(route, priority)
            group_allowed_any = False
            for upstream in order:
                breaker = self.circuits[upstream]
                can_attempt, skip_reason = breaker.allow(now)
                if not can_attempt:
                    attempts.append({"upstream": upstream, "result": skip_reason, "circuit_state": breaker.state})
                    continue
                group_allowed_any = True
                outcome = outcomes.get(upstream, {"status": "error"})
                if outcome.get("status") == "ok":
                    breaker.record(now, ok=True)
                    tiers = self.upstreams[upstream]["pricing"]["tiers"]
                    tier_index, tokens, cost = calculate_cost_pico(tiers, outcome.get("usage", {}))
                    _add_bill(self.total_bill, cost)
                    _add_bill(self.by_tenant.setdefault(op["tenant"], _zero_bill()), cost)
                    _add_bill(self.by_upstream.setdefault(upstream, _zero_bill()), cost)
                    attempts.append({"upstream": upstream, "result": "ok", "circuit_state": breaker.state})
                    base.update(
                        status=200, upstream=upstream,
                        upstream_model=self.upstreams[upstream]["model"],
                        tier_index=tier_index, attempts=attempts,
                        tokens=tokens, cost_pico=cost,
                    )
                    return base
                breaker.record(now, ok=False)
                attempts.append({"upstream": upstream, "result": "error", "circuit_state": breaker.state})
            # Whole priority group skipped/errored -> fail over to the next priority group.
            if not group_allowed_any:
                continue

        base.update(status=503, attempts=attempts)
        return base

    def summary(self, now_ms):
        tenant_totals = sum(bill["total"] for bill in self.by_tenant.values())
        upstream_totals = sum(bill["total"] for bill in self.by_upstream.values())
        return {
            "op": "summary", "timestamp_ms": now_ms,
            "circuits": {name: self.circuits[name].snapshot(now_ms) for name in sorted(self.circuits)},
            "billing": {
                "total": dict(self.total_bill),
                "by_tenant": {key: dict(self.by_tenant[key]) for key in sorted(self.by_tenant)},
                "by_upstream": {key: dict(self.by_upstream[key]) for key in sorted(self.by_upstream)},
                "reconciled": tenant_totals == upstream_totals == self.total_bill["total"],
            },
        }


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
        return {"name": default_name, "valid": False, "error": "invalid case", "results": []}
    name = case.get("name", default_name)
    if not isinstance(name, str) or not name:
        name = default_name
    results = []
    try:
        gw = LLMGateway(case.get("config"))
        _validate_operations(case["operations"])
        for op in case["operations"]:
            if op.get("op") == "request":
                results.append(gw.handle_request(op))
            else:
                results.append(gw.summary(op["timestamp_ms"]))
    except GatewayError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}
