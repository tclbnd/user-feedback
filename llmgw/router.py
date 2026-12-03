"""Basic exact-match router prototype."""


class GatewayError(ValueError):
    """Raised on malformed gateway input."""


def match_route(routes, model):
    for route in routes:
        if route.get("pattern") == model:
            return route
    return None


class CircuitBreaker:
    """Minimal pass-through circuit state stub."""

    def __init__(self, config=None):
        self.state = "CLOSED"
        self.consecutive_failures = 0

    def allow(self, now_ms):
        return True, None

    def record(self, now_ms, *, ok):
        pass

    def snapshot(self, now_ms):
        return {"state": self.state, "consecutive_failures": self.consecutive_failures}
