"""Route matching, deterministic weighted failover rings, and circuit breaking."""
from __future__ import annotations

DEFAULT_CIRCUIT_CONFIG = {
    "window_ms": 60000,
    "min_samples": 5,
    "error_threshold": 0.5,
    "consecutive_failures": 3,
    "cooldown_ms": 30000,
    "half_open_max_probes": 2,
}


class GatewayError(ValueError):
    """Raised on malformed gateway input or illegal usage reports."""


def is_plain_int(value):
    """JSON booleans are ints in Python; the contract rejects them explicitly."""
    return isinstance(value, int) and not isinstance(value, bool)


def match_route(routes, model):
    """Return the route for ``model``.

    Match order: exact pattern > longest trailing-prefix wildcard > default ``*``.
    Returns ``None`` when nothing matches.
    """
    wildcard = None  # (prefix_length, route)
    for route in routes:
        pattern = route["pattern"]
        if pattern == "*":
            continue
        if pattern.endswith("*"):
            prefix = pattern[:-1]
            if model.startswith(prefix) and (wildcard is None or len(prefix) > wildcard[0]):
                wildcard = (len(prefix), route)
        elif pattern == model:
            return route
    if wildcard is not None:
        return wildcard[1]
    for route in routes:
        if route["pattern"] == "*":
            return route
    return None


class CircuitBreaker:
    """Per-upstream CLOSED / OPEN / HALF_OPEN state machine with probe recovery."""

    def __init__(self, config=None):
        cfg = dict(DEFAULT_CIRCUIT_CONFIG)
        if config:
            cfg.update(config)
        self.window_ms = cfg["window_ms"]
        self.min_samples = cfg["min_samples"]
        self.error_threshold = cfg["error_threshold"]
        self.failure_limit = cfg["consecutive_failures"]
        self.cooldown_ms = cfg["cooldown_ms"]
        self.half_open_max_probes = cfg["half_open_max_probes"]

        self.state = "CLOSED"
        self.consecutive_failures = 0
        self.window = []  # list[(timestamp_ms, ok_bool)]
        self.opened_at_ms = None
        self.half_open_probes = 0
        self.half_open_successes = 0

    def allow(self, now_ms):
        """Decide whether an attempt may start at ``now_ms``.

        Returns ``(allowed, skip_reason)``; reason is one of
        ``skipped_circuit_open`` / ``skipped_half_open_limit`` when rejected.
        """
        if self.state == "OPEN":
            if now_ms - self.opened_at_ms < self.cooldown_ms:
                return False, "skipped_circuit_open"
            # Cooldown elapsed: admit a probe under HALF_OPEN.
            self.state = "HALF_OPEN"
            self.half_open_probes = 0
            self.half_open_successes = 0
        if self.state == "HALF_OPEN":
            if self.half_open_probes >= self.half_open_max_probes:
                return False, "skipped_half_open_limit"
            self.half_open_probes += 1
            return True, None
        return True, None

    def record(self, now_ms, *, ok):
        """Apply the outcome of an attempt that was previously allowed."""
        if self.state == "HALF_OPEN":
            if not ok:
                # Any probe failure re-opens immediately and resets statistics.
                self._trip_open(now_ms)
                return
            self.half_open_successes += 1
            if self.half_open_successes >= self.half_open_max_probes:
                # Enough healthy probes: fully close again.
                self.state = "CLOSED"
                self.window.clear()
                self.consecutive_failures = 0
            return

        # CLOSED: prune expired samples (ts <= now - window_ms), then append.
        cutoff = now_ms - self.window_ms
        self.window = [(ts, sample_ok) for ts, sample_ok in self.window if ts > cutoff]
        self.window.append((now_ms, bool(ok)))
        if ok:
            self.consecutive_failures = 0
        else:
            self.consecutive_failures += 1

        if self.consecutive_failures >= self.failure_limit:
            self._trip_open(now_ms)
            return
        if len(self.window) >= self.min_samples:
            errors = sum(1 for _, sample_ok in self.window if not sample_ok)
            if errors / len(self.window) >= self.error_threshold:
                self._trip_open(now_ms)

    def _trip_open(self, now_ms):
        self.state = "OPEN"
        self.opened_at_ms = now_ms
        self.window.clear()
        self.consecutive_failures = 0
        self.half_open_probes = 0
        self.half_open_successes = 0

    def snapshot(self, now_ms):
        """Effective state at ``now_ms`` (cooldown expiry reflected, no mutation)."""
        state = self.state
        if state == "OPEN" and now_ms - self.opened_at_ms >= self.cooldown_ms:
            state = "HALF_OPEN"
        return {"state": state, "consecutive_failures": self.consecutive_failures}
