"""Replay HTTP responses and retry activity for an upstream cluster."""
DEFAULTS = {
    "consecutive_5xx": 5,
    "consecutive_local_origin_failure": 5,
    "split_external_local_origin_errors": False,
    "base_ejection_time_ms": 30000,
    "max_ejection_time_ms": 300000,
    "max_ejection_percent": 10,
    "success_rate_minimum_hosts": 5,
    "success_rate_request_volume": 100,
    "success_rate_stdev_factor": 1900,
    "retry_budget_percent": 20.0,
    "min_retry_concurrency": 3,
}


class OutlierError(ValueError):
    """Invalid case input."""


def load_config(raw):
    return {**DEFAULTS, **(raw or {})}


class Detector:
    def __init__(self, cfg, hosts):
        self.cfg = cfg
        self.hosts = {
            host: dict(host=host, ejected=False, ejection_count=0,
                       consecutive_5xx=0, consecutive_local_origin_failure=0)
            for host in hosts
        }
        self.until = {}
        self.active_retries = 0
        self.ejections = []
        self.unejections = []
        self.rounds = []
        self.retries = []

    def on_response(self, host, t, status, count=1):
        state = self.hosts[host]
        if state["ejected"]:
            return
        if status < 500:
            state["consecutive_5xx"] = 0
            return
        state["consecutive_5xx"] += count
        if state["consecutive_5xx"] >= self.cfg["consecutive_5xx"]:
            duration = self.cfg["base_ejection_time_ms"]
            state["consecutive_5xx"] = 0
            state["ejected"] = True
            state["ejection_count"] += 1
            self.until[host] = t + duration
            self.ejections.append(dict(t=t, host=host, reason="consecutive_5xx",
                                       ejection_count=state["ejection_count"], duration_ms=duration))

    def on_interval(self, t):
        for host, state in self.hosts.items():
            if host in self.until and t >= self.until[host]:
                del self.until[host]
                state["ejected"] = False
                self.unejections.append(dict(t=t, host=host))
        self.rounds.append(dict(t=t, qualified_hosts=0, mean=None, stdev=None, threshold=None))

    def on_retry(self, t, active, pending=0):
        limit = max(self.cfg["min_retry_concurrency"], int(active * self.cfg["retry_budget_percent"] / 100))
        allowed = self.active_retries < limit
        self.active_retries += int(allowed)
        self.retries.append(dict(t=t, allowed=allowed, limit=limit, active_retries=self.active_retries))

    def result(self):
        return dict(ejections=self.ejections, denied=[], unejections=self.unejections,
                    success_rate_rounds=self.rounds, retries=self.retries, hosts=list(self.hosts.values()))


def evaluate_case(payload):
    name, hosts, events = (payload[key] for key in ("name", "hosts", "events"))
    if not isinstance(name, str) or not name or not isinstance(hosts, list) or not hosts:
        raise OutlierError("expected a name and a list of upstream hosts")
    detector = Detector(load_config(payload.get("config")), hosts)
    last = 0
    for event in events:
        t, kind = event["t"], event["type"]
        if type(t) is not int or t < last:
            raise OutlierError("event times must be nondecreasing")
        last = t
        if kind in ("response", "local") and event["host"] not in detector.hosts:
            raise OutlierError(f"unknown host: {event['host']}")

        if kind == "response":
            detector.on_response(event["host"], t, event["status"], event.get("count", 1))
        elif kind == "interval":
            detector.on_interval(t)
        elif kind == "retry":
            detector.on_retry(t, event["active_requests"])
        elif kind == "retry_done":
            detector.active_retries = max(0, detector.active_retries - 1)
        elif kind != "local":
            raise OutlierError(f"unknown event: {kind}")
    return dict(name=name, valid=True, error=None, result=detector.result())
