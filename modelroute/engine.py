"""Route inference requests across backends and track their health.

The circuit state machine follows the sliding-window / threshold semantics of
Resilience4j's CircuitBreaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED) and the
ranking, budget and replay rules documented in the repository README.
"""
import math

DEFAULTS = {"window_ms": 60000, "min_calls": 5, "failure_rate_pct": 50,
            "slow_p95_ms": 2000, "open_ms": 30000, "half_open_permits": 2}
BREAKER_KEYS = set(DEFAULTS)
KNOWN_FEATURES = {"tools", "vision", "json_mode"}


class CaseError(ValueError):
    """Invalid input document."""


def _is_int(value):
    # bool is a subclass of int; the README explicitly rejects booleans.
    return isinstance(value, int) and not isinstance(value, bool)


def _require_int(value, label, minimum=0):
    if not _is_int(value) or value < minimum:
        raise CaseError("%s must be an integer >= %s" % (label, minimum))
    return value


def _require_nonempty_str(value, label):
    if not isinstance(value, str) or not value:
        raise CaseError("%s must be a non-empty string" % label)
    return value


def _require_str_list(value, label):
    if not isinstance(value, list) or not value or any(
            not isinstance(x, str) or not x for x in value):
        raise CaseError("%s must be a non-empty list of non-empty strings" % label)
    return value


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name") or not isinstance(doc["name"], str):
        raise CaseError("expected a named case")

    breaker_in = doc.get("breaker")
    if breaker_in is not None and not isinstance(breaker_in, dict):
        raise CaseError("breaker must be an object")
    breaker_in = breaker_in or {}
    unknown = set(breaker_in) - BREAKER_KEYS
    if unknown:
        raise CaseError("unknown breaker key: %s" % sorted(unknown)[0])
    cfg = dict(DEFAULTS)
    for key, value in breaker_in.items():
        _require_int(value, "breaker.%s" % key, minimum=1)
        cfg[key] = value
    if cfg["failure_rate_pct"] > 100:
        raise CaseError("breaker.failure_rate_pct must be <= 100")

    backends = {}
    for b in doc.get("backends") or []:
        if not isinstance(b, dict):
            raise CaseError("backend must be an object")
        bid = _require_nonempty_str(b.get("id"), "backend.id")
        if bid in backends:
            raise CaseError("duplicate backend id: %s" % bid)
        _require_int(b.get("context_window"), "backend.context_window", minimum=1)
        _require_int(b.get("price_in"), "backend.price_in")
        _require_int(b.get("price_out"), "backend.price_out")
        if "priority" in b:
            _require_int(b["priority"], "backend.priority")
        features = b.get("features", [])
        if not isinstance(features, list) or any(
                not isinstance(f, str) or not f for f in features):
            raise CaseError("backend.features must be a list of non-empty strings")
        if any(f not in KNOWN_FEATURES for f in features):
            raise CaseError("backend.features contains an unknown feature")
        if len(set(features)) != len(features):
            raise CaseError("backend.features must be unique: %s" % bid)
        backends[bid] = b
    if not backends:
        raise CaseError("no backends")

    routes = doc.get("routes")
    if not isinstance(routes, dict) or not routes:
        raise CaseError("routes must be a non-empty object")
    for route_name, chain in routes.items():
        _require_nonempty_str(route_name, "route id")
        if not isinstance(chain, list) or not chain:
            raise CaseError("route %s must be a non-empty fallback chain" % route_name)
        seen = set()
        for tier in chain:
            if not isinstance(tier, list) or not tier:
                raise CaseError("route %s tier must be a non-empty array" % route_name)
            for bid in tier:
                if not isinstance(bid, str) or bid not in backends:
                    raise CaseError("route %s references an unknown backend" % route_name)
                if bid in seen:
                    raise CaseError("route %s contains a duplicate backend" % route_name)
                seen.add(bid)

    tenants = {}
    tenant_docs = doc.get("tenants")
    if not isinstance(tenant_docs, list):
        raise CaseError("tenants must be a list")
    for tenant in tenant_docs:
        if not isinstance(tenant, dict):
            raise CaseError("tenant must be an object")
        tid = _require_nonempty_str(tenant.get("id"), "tenant.id")
        if tid in tenants:
            raise CaseError("duplicate tenant id: %s" % tid)
        tenants[tid] = _require_int(tenant.get("budget"), "tenant.budget")

    events = doc.get("events")
    if not isinstance(events, list):
        raise CaseError("events must be a list")
    last_t, route_ids = None, set()
    for event in events:
        if not isinstance(event, dict):
            raise CaseError("event must be an object")
        etype = event.get("type")
        if etype not in ("outcome", "route"):
            raise CaseError("unknown event type")
        t = _require_int(event.get("t"), "event.t")
        if last_t is not None and t < last_t:
            raise CaseError("event.t must be non-decreasing")
        last_t = t
        if etype == "outcome":
            if not isinstance(event.get("backend"), str) or event["backend"] not in backends:
                raise CaseError("outcome references an unknown backend")
            _require_int(event.get("latency_ms"), "outcome.latency_ms")
            if not isinstance(event.get("ok"), bool):
                raise CaseError("outcome.ok must be a boolean")
        else:
            rid = _require_nonempty_str(event.get("id"), "route event id")
            if rid in route_ids:
                raise CaseError("duplicate route event id: %s" % rid)
            route_ids.add(rid)
            if event.get("tenant") not in tenants:
                raise CaseError("route event references an unknown tenant")
            if event.get("route") not in routes:
                raise CaseError("route event references an unknown route")
            _require_int(event.get("input_tokens"), "route.input_tokens")
            _require_int(event.get("max_tokens"), "route.max_tokens", minimum=1)
            needs = event.get("needs")
            if needs is not None:
                _require_str_list(needs, "route.needs")
    return doc["name"], cfg, backends, routes, tenants, events


def nearest_rank_p95(samples):
    """Nearest-rank p95 over the latencies of the current window samples."""
    if not samples:
        return None
    latencies = sorted(latency for _, latency, _ in samples)
    rank = max(1, math.ceil(0.95 * len(latencies)))
    return latencies[rank - 1]


class Health:
    """CircuitBreaker state for one backend (Resilience4j-style semantics)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.state = "CLOSED"
        # CLOSED: (t, latency_ms, ok) tuples inside the current sliding window.
        self.samples = []
        # HALF_OPEN bookkeeping.
        self.permits = cfg["half_open_permits"]
        self.probe_successes = 0
        self.opened_at = None

    def _transition(self, t, target, log, bid):
        log.append({"t": t, "backend": bid, "from": self.state, "to": target})
        self.state = target
        # Every transition clears the metrics window and probe counters.
        self.samples = []
        self.permits = self.cfg["half_open_permits"]
        self.probe_successes = 0
        self.opened_at = t if target == "OPEN" else None

    def prune(self, t):
        """Keep samples in the half-open window (t - window_ms, t]."""
        floor = t - self.cfg["window_ms"]
        self.samples = [s for s in self.samples if s[0] > floor]

    def tick(self, t, log, bid):
        """Advance an OPEN breaker whose open interval has elapsed."""
        if self.state == "OPEN" and t - self.opened_at >= self.cfg["open_ms"]:
            self._transition(t, "HALF_OPEN", log, bid)

    def record(self, e, log, bid):
        if self.state == "OPEN":
            # Calls while OPEN are not counted toward the window.
            return
        t, latency, ok = e["t"], e["latency_ms"], e["ok"]
        if self.state == "HALF_OPEN":
            self.samples.append((t, latency, ok))
            slow = latency >= self.cfg["slow_p95_ms"]
            if not ok or slow:
                self._transition(t, "OPEN", log, bid)
                return
            self.probe_successes += 1
            if self.probe_successes >= self.cfg["half_open_permits"]:
                self._transition(t, "CLOSED", log, bid)
            return
        self.prune(t)
        self.samples.append((t, latency, ok))
        if len(self.samples) < self.cfg["min_calls"]:
            return
        failures = sum(1 for _, _, sample_ok in self.samples if not sample_ok)
        failure_rate = failures / len(self.samples) * 100
        p95 = nearest_rank_p95(self.samples)
        if failure_rate >= self.cfg["failure_rate_pct"] or p95 >= self.cfg["slow_p95_ms"]:
            self._transition(t, "OPEN", log, bid)

    def try_acquire_probe(self):
        """Consume one HALF_OPEN probe permit; fail when none remain."""
        if self.state != "HALF_OPEN" or self.permits <= 0:
            return False
        self.permits -= 1
        return True

    def window_p95(self, t):
        if self.state != "CLOSED":
            return 0
        self.prune(t)
        p95 = nearest_rank_p95(self.samples)
        return 0 if p95 is None else p95

    def summary(self, t):
        if self.state == "CLOSED":
            self.prune(t)
        p95 = nearest_rank_p95(self.samples)
        failures = sum(1 for _, _, ok in self.samples if not ok)
        return len(self.samples), failures, p95


def estimate_cost(event, backend):
    """Input and reserved output tokens priced separately, ceil per million."""
    raw = (event["input_tokens"] * backend["price_in"]
           + event["max_tokens"] * backend["price_out"])
    return math.ceil(raw / 1_000_000)


def pick(event, chain, backends, health, balances):
    """Walk the fallback chain tier by tier and pick one affordable backend."""
    skipped = []
    for tier_index, tier in enumerate(chain):
        candidates = []
        for bid in tier:
            backend = backends[bid]
            # Capability: the context window must also hold reserved max_tokens.
            if (event["input_tokens"] + event["max_tokens"] > backend["context_window"]
                    or not set(event.get("needs", [])) <= set(backend.get("features", []))):
                skipped.append({"backend": bid, "reason": "CAPABILITY"})
                continue
            h = health[bid]
            if h.state == "OPEN":
                skipped.append({"backend": bid, "reason": "CIRCUIT_OPEN"})
                continue
            if h.state == "HALF_OPEN" and not h.try_acquire_probe():
                # Probe permits exhausted: treat as an open breaker for selection.
                skipped.append({"backend": bid, "reason": "CIRCUIT_OPEN"})
                continue
            cost = estimate_cost(event, backend)
            if cost > balances[event["tenant"]]:
                skipped.append({"backend": bid, "reason": "BUDGET"})
                continue
            candidates.append((
                0 if h.state == "CLOSED" else 1,       # CLOSED backends first
                cost,                                   # then cheaper estimate
                h.window_p95(event["t"]),               # then lower window p95
                -backend.get("priority", 0),            # then higher priority
                [ord(ch) for ch in bid],                # then id code points asc
                bid,
            ))
        if candidates:
            chosen = min(candidates, key=lambda c: c[:-1])
            cost, bid = chosen[1], chosen[-1]
            balances[event["tenant"]] -= cost
            return {"id": event["id"], "backend": bid, "tier": tier_index,
                    "cost": cost, "code": None, "skipped": skipped}
    # No tier yielded a selectable backend; report the furthest stage reached.
    if any(s["reason"] == "BUDGET" for s in skipped):
        code = "BUDGET_EXCEEDED"
    elif any(s["reason"] == "CIRCUIT_OPEN" for s in skipped):
        code = "CIRCUIT_OPEN"
    else:
        code = "NO_CAPABLE_BACKEND"
    return {"id": event["id"], "backend": None, "tier": None, "cost": None,
            "code": code, "skipped": skipped}


def evaluate_case(doc):
    name, cfg, backends, routes, tenants, events = validate(doc)
    health = {bid: Health(cfg) for bid in backends}
    balances = dict(tenants)
    decisions, transitions = [], []
    last_t = 0
    for event in events:
        last_t = event["t"]
        # Events first advance OPEN breakers whose open interval has elapsed.
        for bid in sorted(health):
            health[bid].tick(event["t"], transitions, bid)
        if event["type"] == "outcome":
            health[event["backend"]].record(event, transitions, event["backend"])
        else:
            decisions.append(pick(event, routes[event["route"]], backends,
                                  health, balances))
    backend_rows = []
    for bid in sorted(health):
        calls, failures, p95 = health[bid].summary(last_t)
        backend_rows.append({"id": bid, "state": health[bid].state,
                             "calls": calls, "failures": failures, "p95_ms": p95})
    tenant_rows = [{"id": tid, "remaining": balances[tid]} for tid in sorted(balances)]
    return {"name": name, "valid": True, "error": None,
            "decisions": decisions, "transitions": transitions,
            "backends": backend_rows, "tenants": tenant_rows}
