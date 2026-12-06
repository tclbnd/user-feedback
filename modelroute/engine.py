"""Route inference requests across backends and track their health."""

DEFAULTS = {"window_ms": 60000, "min_calls": 5, "failure_rate_pct": 50,
            "slow_p95_ms": 2000, "open_ms": 30000, "half_open_permits": 2}


class CaseError(ValueError):
    """Invalid input document."""


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    cfg = dict(DEFAULTS, **(doc.get("breaker") or {}))
    backends = {}
    for b in doc.get("backends") or []:
        if not b.get("id") or not isinstance(b.get("context_window"), int):
            raise CaseError("backend needs id and context_window")
        backends[b["id"]] = b
    if not backends:
        raise CaseError("no backends")
    routes = doc.get("routes")
    if not isinstance(routes, dict) or any(bid not in backends for chain in routes.values() for tier in chain for bid in tier):
        raise CaseError("routes must reference known backends")
    tenants = {t["id"]: t["budget"] for t in doc.get("tenants", [])}
    events = doc.get("events")
    if not isinstance(events, list):
        raise CaseError("events must be a list")
    for e in events:
        if e.get("type") not in ("outcome", "route"):
            raise CaseError("unknown event type")
        if e["type"] == "route" and (e.get("tenant") not in tenants or e.get("route") not in routes):
            raise CaseError("route event references unknown tenant or route")
    return doc["name"], cfg, backends, routes, tenants, events


class Health:
    def __init__(self, cfg):
        self.cfg = cfg
        self.state = "CLOSED"
        self.calls = []
        self.opened_at = 0

    def record(self, e, log, bid):
        if self.state == "OPEN":
            return
        self.calls.append((e["latency_ms"], e["ok"]))
        failures = sum(1 for _, ok in self.calls if not ok)
        if len(self.calls) >= self.cfg["min_calls"] and failures / len(self.calls) > self.cfg["failure_rate_pct"] / 100:
            log.append({"t": e["t"], "backend": bid, "from": "CLOSED", "to": "OPEN"})
            self.state, self.opened_at = "OPEN", e["t"]

    def tick(self, t, log, bid):
        if self.state == "OPEN" and t - self.opened_at > self.cfg["open_ms"]:
            log.append({"t": t, "backend": bid, "from": "OPEN", "to": "CLOSED"})
            self.state = "CLOSED"

    def summary(self):
        lat = sorted(x for x, _ in self.calls)
        p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else None
        return len(self.calls), sum(1 for _, ok in self.calls if not ok), p95


def pick(e, chain, backends, health):
    skipped, options = [], []
    for tier_index, tier in enumerate(chain):
        for bid in tier:
            b = backends[bid]
            if e["input_tokens"] > b["context_window"] or not set(e.get("needs", [])) <= set(b.get("features", [])):
                skipped.append({"backend": bid, "reason": "CAPABILITY"})
            elif health[bid].state == "OPEN":
                skipped.append({"backend": bid, "reason": "CIRCUIT_OPEN"})
            else:
                options.append((-b.get("priority", 0), bid, tier_index))
    if not options:
        code = "CIRCUIT_OPEN" if any(s["reason"] == "CIRCUIT_OPEN" for s in skipped) else "NO_CAPABLE_BACKEND"
        return {"id": e["id"], "backend": None, "tier": None, "cost": None, "code": code, "skipped": skipped}
    _, bid, tier_index = min(options)
    b = backends[bid]
    cost = (e["input_tokens"] * b["price_in"] + e["max_tokens"] * b["price_out"]) // 1_000_000
    return {"id": e["id"], "backend": bid, "tier": tier_index, "cost": cost, "code": None, "skipped": skipped}


def evaluate_case(doc):
    name, cfg, backends, routes, tenants, events = validate(doc)
    health = {bid: Health(cfg) for bid in backends}
    decisions, log = [], []
    for e in events:
        for bid in sorted(health):
            health[bid].tick(e["t"], log, bid)
        if e["type"] == "outcome":
            health[e["backend"]].record(e, log, bid=e["backend"])
        else:
            decisions.append(pick(e, routes[e["route"]], backends, health))
    out = []
    for bid in sorted(health):
        calls, failures, p95 = health[bid].summary()
        out.append({"id": bid, "state": health[bid].state, "calls": calls, "failures": failures, "p95_ms": p95})
    return {"name": name, "valid": True, "error": None, "decisions": decisions, "transitions": log,
            "backends": out, "tenants": [{"id": k, "remaining": tenants[k]} for k in sorted(tenants)]}
